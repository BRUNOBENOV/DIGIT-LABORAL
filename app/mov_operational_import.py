"""Promote unambiguous, explicitly authorized MOV rows into ordinary salary records.

Original source remains immutable. Approval is internal, never payment or submission.
Do not guess unclassified concepts, missing months, or contractual allocations.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, UTC
from decimal import Decimal, InvalidOperation
import calendar
import json
import re

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .legacy_salary_mov_import import EVENT_TYPE, event_data
from .models import (CalculationRecord, Employee, EmployeeEvent, HistoricalMovReconciliation,
                     Payroll, PayrollLine, EmploymentPeriod)
from .salary_data import SALARY_TYPES

INTEGRATED = "Integrado como liquidación"
EXTRA_FIELDS = ("HOREXT", "HOR030", "HOR050", "HOR080", "HOR100", "HOR130", "COMREM", "BONIFI", "DESOTR")


def _money(raw):
    try:
        value = Decimal(str(raw))
        if not value.is_finite() or value < 0 or value > 2147483647 or value != value.to_integral_value():
            return None
        return int(value)
    except (ValueError, InvalidOperation, TypeError):
        return None


def simple_mov_amounts(data):
    """Only classify rows where all additional concepts are demonstrably zero."""
    v = data.get("values") or {}
    if v.get("MONEDA") != "Gs." or data.get("warnings"):
        return None
    if not re.fullmatch(r"[a-f0-9]{64}", str(data.get("source_hash") or "")):
        return None
    if any(str(v.get(key) or "").strip() and _money(v[key]) != 0 for key in EXTRA_FIELDS):
        return None
    gross, ips = _money(v.get("SALARI")), _money(v.get("DESIPS"))
    if gross is None or gross <= 0 or ips is None or ips > gross:
        return None
    if ips:
        if abs(Decimal(ips) - Decimal(gross) * Decimal("0.09")) > 1:
            return None
    elif _money(v.get("PATIPS")) != 0:
        return None
    return gross, ips


def salary_snapshot(event, data, amounts, employment_period_id=None):
    gross, ips = amounts
    worker = event.employee
    company = worker.company
    period = data["period"]
    inputs = dict(kind="salary", month=period, company_id=company.id, employee_id=worker.id,
                  salary=gross, apply_ips="on" if ips else "off",
                  legacy_mov_event_id=event.id, legacy_mov_source_hash=data["source_hash"],
                  legacy_mov_original=data["values"])
    # Do not invent hours, payment date, payment method, or current salary.
    result = dict(kind="salary", title="Liquidación de salario", period=period,
                  gross=gross, discounts=ips, net=gross-ips,
                  earnings=[dict(label="Salario del período", amount=gross, formula="Importe original registrado")],
                  deductions=[dict(label="Aporte IPS del trabajador", amount=ips,
                                   formula="Descuento original registrado")] if ips else [],
                  identity=dict(employee=worker.full_name, employer=company.legal_name),
                  facts=[], warnings=[], notes=["Importes originales conservados. Sin constancia de pago ni presentación externa."],
                  copies=2, net_label="Neto a percibir")
    if employment_period_id is not None:
        inputs["employment_period_id"] = str(employment_period_id)
        result["employment_period_id"] = employment_period_id
    return inputs, result


def promote_uploaded_mov(db, user, parsed, plan, allowed_ids, year, today):
    """Process the chosen exercise of the exact reviewed upload, across the studio.

    Existing operational records of any status and payrolls of any status block
    creation, as do multiple MOV rows, prior links and mixed employment periods.
    """
    approved_sources = {}
    for row in parsed["rows"]:
        if not row["period"].startswith(f"{year:04d}-"):
            continue
        key = row["legacy_key"]
        if plan["states"].get(key) not in {"listo", "ya_importado"}:
            continue
        employee_id = plan["employee_mapping"].get(key)
        if employee_id:
            approved_sources[(employee_id, row["source_hash"])] = row
    if not approved_sources:
        return Counter()
    ids = set(allowed_ids)
    start, end = date(year, 1, 1), date(year, 12, 31)
    events = list(db.scalars(select(EmployeeEvent).join(Employee).where(
        Employee.company_id.in_(ids), EmployeeEvent.event_type == EVENT_TYPE,
        EmployeeEvent.effective_date.between(start, end)
    ).options(selectinload(EmployeeEvent.employee).selectinload(Employee.company))))
    by_month = Counter((event.employee_id, event.effective_date.strftime("%Y-%m")) for event in events)
    reviewed = {x.event_id for x in db.scalars(select(HistoricalMovReconciliation).where(
        HistoricalMovReconciliation.company_id.in_(ids)))}
    occupied = set(db.execute(select(CalculationRecord.employee_id, CalculationRecord.reference_period).where(
        CalculationRecord.company_id.in_(ids), CalculationRecord.calculation_type.in_(SALARY_TYPES),
        CalculationRecord.reference_period.between(f"{year}-01", f"{year}-12"))).all())
    occupied.update(db.execute(select(PayrollLine.employee_id, Payroll.period).join(Payroll).where(
        Payroll.company_id.in_(ids), Payroll.period.between(f"{year}-01", f"{year}-12"))).all())
    links = defaultdict(list)
    for link in db.scalars(select(EmploymentPeriod).join(Employee).where(
        Employee.company_id.in_(ids), EmploymentPeriod.admission_date <= end,
        (EmploymentPeriod.termination_date.is_(None) | (EmploymentPeriod.termination_date >= start)),
        EmploymentPeriod.status.in_(("Vigente", "Cerrado")))):
        links[link.employee_id].append(link)
    counts = Counter()
    pending = []
    def flush_pending():
        if not pending:
            return
        db.flush()
        for event, data, record in pending:
            db.add(HistoricalMovReconciliation(
                studio_id=event.employee.company.studio_id, company_id=record.company_id,
                employee_id=record.employee_id, event_id=event.id, calculation_record_id=record.id,
                status=INTEGRATED, source_hash=data["source_hash"],
                notes="Integración autorizada del archivo actualizado; sin pago ni presentación oficial.",
                reviewed_by=user.email, reviewed_at=datetime.now(UTC)))
        db.flush()
        pending.clear()
    for event in events:
        data = event_data(event.detail) or {}
        if (event.employee_id, data.get("source_hash")) not in approved_sources:
            continue
        period = event.effective_date.strftime("%Y-%m")
        key = (event.employee_id, period)
        if event.id in reviewed or key in occupied:
            counts["existing"] += 1
            continue
        first = event.effective_date.replace(day=1)
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        # Current/incomplete month is not a verified full-month historical payment.
        if last > today:
            counts["incomplete"] += 1
            continue
        worker = event.employee
        effective = [link for link in links[worker.id] if link.admission_date <= last
                     and (link.termination_date is None or link.termination_date >= first)]
        if (data.get("period") != period or by_month[key] != 1 or len(effective) > 1
                or (not effective and (worker.admission_date > last or
                    (worker.termination_date and worker.termination_date < first)))):
            counts["review"] += 1
            continue
        amounts = simple_mov_amounts(data)
        if not amounts or event.amount != amounts[0]:
            counts["review"] += 1
            continue
        inputs, result = salary_snapshot(event, data, amounts, effective[0].id if effective else None)
        record = CalculationRecord(company_id=worker.company_id, employee_id=worker.id,
                                   calculation_type="suite_salary", reference_period=period,
                                   input_json=json.dumps(inputs, ensure_ascii=False),
                                   result_json=json.dumps(result, ensure_ascii=False),
                                   amount=result["net"], status="Aprobado", source="Digit Laboral",
                                   notes="Importación autorizada: importes originales conservados.",
                                   created_by=user.email)
        db.add(record)
        pending.append((event, data, record))
        occupied.add(key)
        counts["integrated"] += 1
        if len(pending) >= 200:
            flush_pending()
    flush_pending()
    return counts
