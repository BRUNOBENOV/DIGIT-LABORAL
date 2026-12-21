"""Prepare employee salaries with the same rules as the individual calculator.

No period is written from a preview. A fresh server calculation must match each
selected row. The evidence kept with a receipt is also checked by the existing
approval, payroll and export paths.
"""
from __future__ import annotations

import hashlib
import json
import re
from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import or_, select

from . import main as core
from .models import (CalculationRecord, Employee, EmployeeComplianceProfile, EmployeeExit,
                     EmploymentPeriod, EmploymentPeriodSalary, LaborOperation, Payroll, PayrollLine, PayrollComplianceDetail,
                     ReopSalaryMonth, Vacation)
from .payroll_calendar import (daytime_shift, has_night_schedule, monthly_profile_candidate,
                               monthly_salary_type)
from .rei_rectification import linked_documents, period_protection
from .reop_ledger import doc_key
from .salary_data import (APPROVED, PENDING, calculation_fingerprint, object_json,
                          salary_query, select_salary_versions, validate_rectification_scope)
from .salary_history import employee_salary_history
from .salary_ips import REGIMES
from .salary_month_defaults import salary_month_defaults
from .salary_novelties import salary_novelties
from .salary_reconciliation import verified_daily
from .vacation_payment_offset import salary_offsets

PAGE_SIZE = 50
SOURCE = "Centro laboral"
TAG = "salary_automation"
METHODS = ("Efectivo", "Banco", "Cheque", "Giro")
BONUSES = ("premios", "regalias", "gratificaciones", "grado", "dietas", "complemento", "antiguedad")
AMOUNTS = {"commissions", "bonuses", "daily_rate"}
HOURS = {"hours_worked", "day_extra_hours", "night_extra_hours"}
OPTIONS = AMOUNTS | HOURS | {"entry_paid", "entry_evidence", "days_worked", "payment_method", "reop_bonuses_category",
                             "ips_regime", "ips_reason", "reference"}
LIMIT = 2_147_483_647


def digest(value):
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def bounds(period):
    if not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", period or ""):
        raise ValueError("Elegí un mes válido.")
    first = date.fromisoformat(period + "-01")
    if first > core.current_paraguay_date():
        raise ValueError("Todavía no empezó ese período.")
    return first, first.replace(day=monthrange(first.year, first.month)[1])


def edits(raw):
    """Only exceptional inputs may be supplied. Never accept totals, rates or base salary."""
    if not isinstance(raw, dict) or not raw.keys() <= OPTIONS:
        raise ValueError("Se recibieron campos no admitidos para el salario.")
    data = {}
    for key, value in raw.items():
        if not isinstance(value, str) or len(value) > 180:
            raise ValueError("Verificá los datos variables del salario.")
        value = value.strip()
        if not value:
            continue
        if key in AMOUNTS | {"days_worked", "entry_paid"}:
            if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) > (LIMIT if key in AMOUNTS else 31):
                raise ValueError("Ingresá días e importes enteros sin separadores.")
            value = str(int(value))
        if key in HOURS:
            value = value.replace(",", ".")
            places = 2 if key == "hours_worked" else 6
            if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1," + str(places) + "})?", value) or Decimal(value) > 744:
                raise ValueError("Revisá el número de horas.")
        if ((key == "payment_method" and value not in METHODS)
                or (key == "ips_regime" and value not in REGIMES)
                or (key == "reop_bonuses_category" and value not in BONUSES)):
            raise ValueError("Revisá el régimen IPS, el medio de pago y el rubro de bonificación.")
        if (key, value) not in {("payment_method", "Efectivo"), ("ips_regime", "general")}:
            data[key] = value
    return data


def source_data(db, employee, period, nov, profile=None):
    """Sources whose changes invalidate a previously generated salary."""
    first, last = bounds(period)
    if profile is None:
        profile = db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id == employee.id))
    defaults = salary_month_defaults(db, employee, period)
    periods = list(db.scalars(select(EmploymentPeriod).where(
        EmploymentPeriod.employee_id == employee.id, EmploymentPeriod.status.in_(("Vigente", "Cerrado")),
        EmploymentPeriod.admission_date <= last,
        or_(EmploymentPeriod.termination_date.is_(None), EmploymentPeriod.termination_date >= first)
    ).order_by(EmploymentPeriod.id)))
    entry = (first < employee.admission_date <= last and defaults["partial"]
             and defaults["period_start"] == employee.admission_date.isoformat()
             and defaults["period_end"] == last.isoformat() and nov["pay_basis"] == "monthly"
             and not nov["events"] and not nov.get("reposo_present") and not nov["daily_attendance"]
             and all(p.admission_date == employee.admission_date for p in periods))
    if (len(periods) > 1 or (defaults["partial"] or employee.admission_date > first) and not entry
            or employee.termination_date and employee.termination_date <= last
            or "parcial" in (employee.contract_type or "").casefold()
            or any((p.admission_date > first and not entry) or p.termination_date and p.termination_date <= last
                   for p in periods)):
        raise ValueError("Ingreso, egreso o vínculo parcial o mixto. Verificá el tramo en el salario individual.")
    if db.scalar(select(EmployeeExit.id).where(
            EmployeeExit.company_id == employee.company_id, EmployeeExit.employee_id == employee.id,
            EmployeeExit.status != "Cancelado", EmployeeExit.effective_date.between(first, last)).limit(1)):
        raise ValueError("Hay un egreso en este mes. Verificá el último salario y la liquidación final.")
    history = employee_salary_history(db, employee.id)
    reference_date = max(first, employee.admission_date)
    if (any(reference_date < h.effective_from <= last for h in history) or periods and db.scalar(
            select(EmploymentPeriodSalary.id).where(EmploymentPeriodSalary.employment_period_id == periods[0].id,
                EmploymentPeriodSalary.effective_from > reference_date, EmploymentPeriodSalary.effective_from <= last).limit(1))):
        raise ValueError("El sueldo cambió dentro del mes. Revisá los tramos salariales.")
    if nov["requires_review"] and not entry:
        if nov.get("month31_reconciliation"):
            raise ValueError("Mes de 31 días con ausencias. Conciliá los días remunerados con la planilla REI.")
        reason = next((t for t in nov["warnings"] if "No hay una asistencia" not in t
                       and not t.startswith("Las horas registradas")), "")
        raise ValueError(reason or "Falta revisar los movimientos del mes.")
    offsets = salary_offsets(db, employee, period)
    vacations = list(db.scalars(select(Vacation).where(
        Vacation.employee_id == employee.id, Vacation.start_date <= last, Vacation.end_date >= first,
        Vacation.status.in_(("Pendiente", "Aprobada", "Completada"))).order_by(Vacation.id)))
    if (defaults.get("vacation_salary_draft") or any(v.status == "Pendiente" for v in vacations)
            or {v.id for v in vacations} != {v["vacation_id"] for v in offsets}):
        raise ValueError("Vacaciones sin imputación confirmada en el mes. Revisá el pago y su distribución.")
    if entry and (offsets or vacations or nov["advance_proposal"]["rows"]):
        raise ValueError("El ingreso tiene movimientos adicionales. Revisá el tramo individualmente.")
    if nov.get("unpaid_days") and offsets:
        raise ValueError("Coinciden vacaciones pagadas y ausencias sin goce. Revisá el prorrateo individual.")
    advances = nov["advance_proposal"]
    warnings = [s for s in advances["warnings"] if not s.startswith("Ya hay un salario aprobado")]
    if warnings:
        raise ValueError(warnings[0])
    if advances["rows"] and any(not r["delivered"] or not r["payment_method"]
                                 or date.fromisoformat(r["date"]) > core.current_paraguay_date() for r in advances["rows"]):
        raise ValueError("Anticipo pendiente de entrega, fecha o medio de pago. Revisá el movimiento.")
    hours = list(db.scalars(select(LaborOperation).where(
        LaborOperation.company_id == employee.company_id, LaborOperation.employee_id == employee.id,
        LaborOperation.operation_type == "hours", LaborOperation.effective_date.between(first, last),
        LaborOperation.status != "Anulado").order_by(LaborOperation.id)))
    if len(hours) != len({h.effective_date for h in hours}) or any(
            h.status != "Aprobado" or h.end_date and h.end_date != h.effective_date for h in hours):
        raise ValueError("Hay jornadas duplicadas, extendidas o sin aprobar. Revisá las marcaciones.")
    extra = Decimal("0")
    for op in hours:
        values = object_json(op.payload_json)
        x = Decimal(str(values.get("overtime_hours") or 0))
        regular = Decimal(str(values.get("regular_hours") or 0))
        if not (x.is_finite() and regular.is_finite() and 0 <= x <= 24 and 0 < regular <= 24 - x):
            raise ValueError("Revisá las horas ordinarias y extraordinarias de cada jornada.")
        extra += x
    evidence = {
        "company": [employee.company_id, employee.company.ruc, employee.company.legal_name],
        "employee": [employee.id, employee.document_number, employee.full_name, employee.admission_date,
                     employee.termination_date, employee.contract_type, employee.payment_frequency, employee.status,
                     employee.position, employee.branch_id, employee.ips_contributor],
        "schedule": [profile.shift, profile.daily_hours, profile.weekly_hours, profile.salary_type,
                     profile.work_schedule, profile.dependent_children] if profile else None,
        "links": [p.id for p in periods], "salary": defaults["salary"],
        "forecast": [defaults["expected_days"], defaults["expected_hours"]],
        "events": nov["fingerprint"], "advances": advances["rows"], "vacations": offsets,
        "hours": [(op.id, op.effective_date, op.payload_json) for op in hours],
    }
    return defaults, history, extra, digest(evidence)


def receipt_hash(data, result):
    return digest([data, {k: v for k, v in result.items() if k != TAG},
                   {k: v for k, v in result[TAG].items() if k != "signature"}])


def verify_source(db, worker, data, result, nov):
    metadata = result.get(TAG)
    if (not isinstance(metadata, dict) or not worker or data.get("employee_id") != str(worker.id)
            or data.get("company_id") != str(worker.company_id) or data.get("month") != nov["period"]
            or metadata.get("signature") != receipt_hash(data, result)):
        raise ValueError("Cambió el contenido del salario preparado. Revisá el comprobante.")
    if bounds(nov["period"])[1] > core.current_paraguay_date():
        raise ValueError("El mes está en curso. Completá el período antes de aprobar el salario.")
    month = nov["period"]
    current = [r for r in db.scalars(salary_query(worker.company_id, month, worker.id))
               if r.status != "Rectificado"]
    if (len(current) != 1 or not auto_record(current[0]) or current[0].status not in APPROVED | PENDING
            or current[0].amount != result["net"] or object_json(current[0].input_json) != data
            or object_json(current[0].result_json) != result):
        raise ValueError("El recibo ya no es la única versión vigente del mes. Revisá el historial.")
    item = current[0]
    if item.status in PENDING:
        locks, blocked = period_protection(db, worker.company_id, month, [worker.id])
        if (locks or blocked[worker.id] or worker.company.status != "Activa"
                or db.scalar(select(Payroll.id).where(Payroll.company_id == worker.company_id, Payroll.period == month))
                or doc_key(worker.document_number) in remote_documents(db, worker.company_id, month)
                or linked_documents(db, [item.id])[item.id]):
            raise ValueError("El mes o el comprobante tienen movimientos asociados. Conciliá antes de aprobar.")
    if metadata.get("origin_id") or data.get("rectifies_record_id"):
        old = db.get(CalculationRecord, metadata["origin_id"])
        if (not old or old.status != "Rectificado" or not auto_record(old) or old.employee_id != worker.id
                or old.company_id != worker.company_id or old.reference_period != month
                or str(old.id) != data.get("rectifies_record_id") or old.amount != object_json(old.result_json).get("net")
                or calculation_fingerprint(old) != metadata.get("origin_hash")):
            raise ValueError("Cambió el antecedente de la actualización. Verificá el historial del salario.")
        if item.status in PENDING:
            validate_rectification_scope(db, old, month, data, result)
    if source_data(db, worker, month, nov)[3] != metadata["sources"]:
        raise ValueError("Cambiaron los datos del legajo o las novedades. Volvé a preparar el salario.")


def calculate_row(db, employee, profile, period, options, row):
    from .calculator_routes import calculate_scoped, context
    daily = verified_daily(employee, profile)
    monthly = monthly_profile_candidate(employee, profile) and (
        monthly_salary_type(employee.payment_frequency) or monthly_salary_type(getattr(profile, "salary_type", None)))
    if not daily and not monthly:
        raise ValueError("Confirmá en el legajo si el salario es mensual o a jornal.")
    if profile and (not daytime_shift(profile.shift) or has_night_schedule(profile.work_schedule)):
        raise ValueError("Jornada nocturna o mixta. Revisá la modalidad y los recargos individualmente.")
    if profile and profile.dependent_children:
        raise ValueError("Verificá el derecho a bonificación familiar en el cálculo individual.")
    basis = "daily" if daily else "monthly"
    row["daily"] = daily
    nov = salary_novelties(db, employee.company_id, employee.id, period, basis)
    row["events"] = [f'{e["type"]} · {e["status"]}' for e in nov["events"] if e["type"] != "Horas"]
    row["unpaid"] = nov["unpaid_days"]
    row["leave"] = nov["paid_leave_days"]
    defaults, history, extra, sources = source_data(db, employee, period, nov, profile)
    if not daily and int(defaults["salary"] or "0") <= 0:
        raise ValueError("Falta el salario vigente en el legajo.")
    row.update(editable=True, base=int(defaults["salary"] or 0), extra=str(extra))
    data = context("salary")["values"]
    code = options.get("ips_regime", "general")
    if not employee.ips_contributor and code != "general":
        raise ValueError("El funcionario figura sin aporte IPS. Revisá el régimen en el legajo.")
    _, personal, employer = REGIMES[code]
    data.update(kind="salary", company_id=str(employee.company_id), employee_id=str(employee.id),
                employer=employee.company.legal_name, ruc=employee.company.ruc, employee=employee.full_name,
                ci=employee.document_number, position=employee.position, month=period, pay_basis=basis,
                salary=defaults["salary"], period_start=defaults["period_start"], period_end=defaults["period_end"],
                days_paid=defaults["days_paid"], monthly_proration_rounding="ips_truncate",
                apply_ips="on" if employee.ips_contributor else "", ips_regime=code, ips_rate=personal,
                employer_rate=employer, payment_date="", payment_method="Efectivo")
    data.update({k: v for k, v in options.items() if k not in {"entry_paid", "entry_evidence"}})
    observed = nov["can_apply_attendance"]
    days = (nov["observed_worked_days"] if observed else defaults["expected_days"])
    hours = (nov["observed_ordinary_hours"] if observed else defaults["expected_hours"])
    row.update(proposed_days=days, proposed_hours=hours, attendance="Registros" if observed else "Calendario")
    if defaults["partial"]:
        first, last = bounds(period)
        row.update(entry=defaults["period_start"], maximum_paid=int(defaults["days_paid"]))
        if (not {"days_worked", "hours_worked", "entry_paid", "entry_evidence"} <= options.keys()
                or not 0 < int(options["entry_paid"]) <= row["maximum_paid"]
                or len(options["entry_evidence"]) < 12):
            raise ValueError("Ingreso en el mes. Confirmá días remunerados, jornadas, horas y respaldo en Ajustar.")
        data.update(days_paid=options["entry_paid"], partial_link_reviewed="on",
                    partial_link_evidence=options["entry_evidence"])
        from .partial_month_salary import verify_partial_salary
        verify_partial_salary(employee, first, last, data)
    elif "entry_paid" in options or "entry_evidence" in options:
        raise ValueError("El vínculo ocupa el mes completo. Revisá las fechas de ingreso.")
    if daily:
        if not nov.get("daily_reposo_eligible") or not observed:
            raise ValueError("Falta asistencia diaria aprobada o hay novedades pendientes para el jornal.")
        if not int(options.get("daily_rate", 0)):
            raise ValueError("Ingresá el jornal pactado y revisá las marcaciones del mes.")
        data.update(days_paid=str(days), novelties_attendance_confirmed="on",
                    novelties_fingerprint=nov["fingerprint"])
    elif "daily_rate" in options:
        raise ValueError("El legajo es mensual. Revisá la modalidad.")
    if "days_worked" in options or "hours_worked" in options:
        if daily or not {"days_worked", "hours_worked"} <= options.keys():
            raise ValueError("Completá jornadas y horas juntas. Para jornaleros usá las marcaciones aprobadas.")
        days, hours = int(options["days_worked"]), options["hours_worked"]
        if observed and (days < nov["observed_worked_days"] or Decimal(hours) < Decimal(nov["observed_ordinary_hours"])):
            raise ValueError("Los valores no pueden omitir jornadas u horas ya aprobadas.")
        row["attendance"] = "Revisada"
    elif not observed and (not profile or not profile.daily_hours or not profile.weekly_hours):
        raise ValueError("Falta horario en el legajo. Ingresá las jornadas y horas verificadas.")
    elif not daily and not observed:
        data["forecast_prefilled"] = "on"
    elif not daily and observed and (days != defaults["expected_days"] or Decimal(hours) != Decimal(str(defaults["expected_hours"] or 0))):
        raise ValueError("Las marcaciones difieren del calendario. Completá las jornadas y horas reales.")
    if days is None or hours is None or (int(days) == 0) != (Decimal(str(hours)) == 0):
        raise ValueError("Verificá las jornadas y horas ordinarias trabajadas.")
    data.update(days_worked=str(days), hours_worked=str(hours))
    extras = sum(Decimal(data.get(k) or "0") for k in ("day_extra_hours", "night_extra_hours"))
    if extra and extra != extras:
        raise ValueError(f"Clasificá las {extra} horas extra registradas entre diurnas y nocturnas.")
    if Decimal(str(hours)) + extras > int(days) * 24:
        raise ValueError("Las horas acumuladas exceden las jornadas informadas.")
    if int(data.get("bonuses") or 0) and not data.get("reop_bonuses_category"):
        raise ValueError("Seleccioná el rubro REOP de la bonificación.")
    if code != "general" and len(options.get("ips_reason", "")) < 3:
        raise ValueError("Indicá el respaldo del régimen especial IPS.")
    scoped = dict(company=employee.company, employee=employee, salary_history=history)
    result = calculate_scoped(data, db, scoped)
    if int(data.get("advances") or 0) != nov["advance_proposal"]["total"]:
        raise ValueError("Falta verificar los anticipos entregados y el período de descuento.")
    if result.get("partial") or result.get("vacation_separate_pending") or result["net"] < 0:
        raise ValueError("Hay conceptos pendientes de conciliación. Revisá el salario individual.")
    if int(data["days_paid"]) < int(data["days_worked"]) or any(
            result.get(k, 0) > LIMIT for k in ("gross", "net", "discounts", "employer_contribution")):
        raise ValueError("Revisá los días remunerados, la asistencia y los límites de importes.")
    result[TAG] = {"sources": sources, "options": options, "attendance": row["attendance"]}
    result["notes"].append("Preparación mensual por empresa. Verificá la asistencia y los conceptos antes de aprobar.")
    return data, result


def remote_documents(db, company_id, period):
    snapshot = db.get(ReopSalaryMonth, (company_id, period))
    remote = set()
    if snapshot and isinstance(snapshot.snapshots, dict):
        for batch in snapshot.snapshots.values():
            if isinstance(batch, dict):
                remote.update(doc_key(item.get("document")) for item in batch.get("records", []) if isinstance(item, dict))
    return remote


def roster(db, company_id, period, lock=False):
    first, last = bounds(period)
    links = select(EmploymentPeriod.employee_id).where(EmploymentPeriod.status.in_(("Vigente", "Cerrado")),
        EmploymentPeriod.admission_date <= last,
        or_(EmploymentPeriod.termination_date.is_(None), EmploymentPeriod.termination_date >= first))
    active = (Employee.status.in_(("Activo", "Desvinculado")) & (Employee.admission_date <= last)
              & or_(Employee.termination_date.is_(None), Employee.termination_date >= first))
    query = select(Employee).where(Employee.company_id == company_id,
        or_(active, Employee.id.in_(links))).order_by(Employee.id)
    workers = list(db.scalars(query.with_for_update() if lock else query))
    query = salary_query(company_id, period)
    records = defaultdict(list)
    for record in db.scalars(query.with_for_update() if lock else query):
        if record.status != "Rectificado":
            records[record.employee_id].append(record)
    payroll_query = select(Payroll).where(Payroll.company_id == company_id, Payroll.period == period)
    payroll = db.scalar(payroll_query.with_for_update() if lock else payroll_query)
    ids = [w.id for w in workers]
    global_locks, protected = period_protection(db, company_id, period, ids)
    if payroll:
        global_locks.append(f"Nómina #{payroll.id} · {payroll.status}")
    remote = remote_documents(db, company_id, period)
    documents = Counter(doc_key(w.document_number) for w in workers)
    for worker in workers:
        key = doc_key(worker.document_number)
        if not key or documents[key] > 1:
            protected[worker.id].append("Cédula faltante o duplicada. Revisá los legajos.")
        if key in remote:
            protected[worker.id].append("Figura en la consulta de REOP. Verificá el comprobante antes de continuar.")
    return workers, records, payroll, list(dict.fromkeys(global_locks)), protected


def describe(row, data, saved):
    metadata = saved.get(TAG) or {}
    row.update(gross=saved["gross"], net=saved["net"], discounts=saved["discounts"],
               employer=saved.get("employer_contribution", 0),
               ips=sum(d["amount"] for d in saved["deductions"] if d["label"] == "Aporte IPS del trabajador"),
               advances=int(data.get("advances") or 0), vacation=int(data.get("vacation_paid_offset") or 0),
               paid=data["days_paid"], days=data["days_worked"], hours=data["hours_worked"],
               method=data["payment_method"], warnings=saved.get("warnings", []),
               earnings=saved["earnings"], deductions=saved["deductions"],
               regime=REGIMES.get(data.get("ips_regime"), ("",))[0] if row["contributor"] else "Sin aporte IPS",
               attendance=metadata.get("attendance", row.get("attendance", "")))


def auto_record(item):
    return (item.source == SOURCE and item.calculation_type == "suite_salary"
            and isinstance(object_json(item.result_json).get(TAG), dict))


def analyze(db, company, period, *, page=1, search="", overrides=None, lock=False):
    first, last = bounds(period)
    workers, records, payroll, guards, blocked = roster(db, company.id, period, lock)
    if company.status != "Activa":
        guards.append("Verificá el estado de la empresa antes de preparar salarios.")
    total = len(workers)
    lookup = search.casefold().strip()
    if lookup:
        workers = [w for w in workers if lookup in w.full_name.casefold()
                   or lookup in str(w.employee_code or "") or doc_key(lookup) in doc_key(w.document_number)]
    workers.sort(key=lambda w: (w.full_name.casefold(), w.id))
    pages = max(1, (len(workers) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    group = workers[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    ids = [w.id for w in group]
    profiles = {p.employee_id: p for p in db.scalars(select(EmployeeComplianceProfile).where(
        EmployeeComplianceProfile.employee_id.in_(ids)))}
    links = linked_documents(db, [c.id for eid in ids for c in records[eid]])
    previous = (first - timedelta(days=1)).strftime("%Y-%m")
    prior = select_salary_versions(db.scalars(salary_query(company.id, previous).where(
        CalculationRecord.employee_id.in_(ids))))
    prior_net = {key: item.amount for key, item in prior.items() if item.status in APPROVED}
    for eid, net in db.execute(select(PayrollLine.employee_id, PayrollLine.net).join(Payroll).where(
            Payroll.company_id == company.id, Payroll.period == previous, Payroll.status == "Cerrada",
            PayrollLine.employee_id.in_(ids))):
        prior_net.setdefault(eid, net)
    rows, proposals = [], {}
    for worker in group:
        eid = worker.id
        found = records[eid]
        row = dict(id=eid, name=worker.full_name, code=worker.employee_code, document=worker.document_number,
                   contributor=worker.ips_contributor, previous=prior_net.get(eid), status="review", editable=False,
                   events=[], options={}, issues=[], net=None)
        rows.append(row)
        old = found[0] if found else None
        if old:
            row.update(record=old.id, record_status=old.status, original_net=old.amount,
                       can_open=old.source == SOURCE and old.calculation_type == "suite_salary")
            if len(found) > 1:
                row["issues"].append("Hay varias versiones. Revisá el historial antes de continuar.")
                continue
            if old.status in APPROVED:
                row.update(status="approved", net=old.amount)
                continue
            if old.status != "Borrador" or not auto_record(old):
                row.update(status="existing", net=old.amount)
                row["issues"].append("El salario ya tiene un registro. Se conserva para su revisión individual.")
                continue
        if guards or blocked[eid] or old and links[old.id]:
            row["issues"] = blocked[eid] + (links[old.id] if old else [])
            row["status"] = "protected"
            continue
        if worker.status != "Activo" or worker.admission_date > last:
            row["issues"].append("El legajo requiere revisar las fechas o el estado del vínculo.")
            continue
        try:
            original = object_json(old.result_json) if old else None
            if old and (old.notes or old.amount != original.get("net")
                        or original[TAG].get("signature") != receipt_hash(object_json(old.input_json), original)):
                raise ValueError("El borrador fue editado. Conservá los ajustes y revisalo individualmente.")
            stored_options = original[TAG]["options"] if old else {}
            row["options"] = options = edits((overrides or {}).get(eid, stored_options))
            data, result = calculate_row(db, worker, profiles.get(eid), period, options, row)
            describe(row, data, result)
            if old:
                # Issuance dates alone must not trigger a new salary every day.
                equivalent = (original[TAG]["sources"] == result[TAG]["sources"] and stored_options == options
                              and all(original.get(k) == result.get(k) for k in
                                      ("gross", "net", "earnings", "deductions", "employer_contribution", "engine_version")))
                if equivalent:
                    data, result = object_json(old.input_json), original
                    row["status"] = "draft"
                else:
                    validate_rectification_scope(db, old, period, data, result)
                    data.update(rectifies_record_id=str(old.id),
                                rectification_reason="Actualización de novedades y conceptos del mes")
                    result[TAG].update(origin_id=old.id, origin_hash=calculation_fingerprint(old))
                    row["status"] = "update"
            else:
                row["status"] = "new"
            result[TAG]["signature"] = receipt_hash(data, result)
            row["token"] = digest([company.id, period, eid, row["status"], old.id if old else None,
                                   result[TAG]["signature"], row["previous"]])
            proposals[eid] = (row, data, result, old)
        except (ValueError, ArithmeticError, KeyError, TypeError) as exc:
            row["issues"].append(str(exc) if isinstance(exc, ValueError) else
                                 "Verificá los importes y los respaldos del legajo.")
    approved = sum(len(records[w.id]) == 1 and records[w.id][0].status in APPROVED for w in workers)
    roster_ids = {w.id for w in workers}
    complete = bool(total and not lookup and approved == total
                    and not any(v for k, v in records.items() if k not in roster_ids))
    can_consolidate = (complete and not guards and all(not blocked[w.id] and auto_record(records[w.id][0])
                      for w in workers))
    payroll_token, payroll_net = None, None
    if can_consolidate:
        items = [records[w.id][0] for w in workers]
        if sum(object_json(item.result_json).get("gross", LIMIT + 1) or 0 for item in items) > LIMIT:
            guards.append("Los haberes totales exceden el límite de la nómina. Revisá la consolidación.")
            can_consolidate = False
        else:
            payroll_token = digest([company.id, period, [(r.employee_id, r.id, r.amount,
                                   calculation_fingerprint(r)) for r in items]])
            payroll_net = sum(r.amount for r in items)
    return dict(company=company.legal_name, payroll_token=payroll_token, payroll_net=payroll_net, company_id=company.id, period=period, total=total,
                previous=previous, count=len(workers), page=page, pages=pages, rows=rows,
                can_approve=last <= core.current_paraguay_date(),
                approved=approved, guards=guards, payroll_id=payroll.id if payroll else None,
                all_approved=complete, can_consolidate=can_consolidate), proposals


def commit_selected(db, user, company, period, proposals, selected, action):
    """Validate the entire selection before changing any status, then commit exactly once."""
    from fastapi import HTTPException
    if action == "approve" and bounds(period)[1] > core.current_paraguay_date():
        raise HTTPException(409, "Esperá al cierre del mes para aprobar.")
    if action == "approve" and user.role not in {"administrador", "contador"}:
        raise HTTPException(403, "Tu perfil puede preparar borradores. La aprobación requiere un contador o administrador.")
    allowed = {"draft"} if action == "approve" else {"new", "update"}
    for key, token in selected.items():
        proposal = proposals.get(key)
        if not proposal or proposal[0]["status"] not in allowed or proposal[0]["token"] != token:
            raise HTTPException(409, "La selección o las novedades cambiaron. Analizá de nuevo el mes.")
        if action == "approve":
            item = proposal[3]
            core._revalidate_calculation_before_approval(item, db)
            if item.status != "Borrador":
                raise HTTPException(409, "El estado del borrador cambió.")
    saved = []
    for key in sorted(selected):
        row, data, result, old = proposals[key]
        if action == "approve":
            item = old
            item.status = "Aprobado"
            event = "aprobar_salario_mensual"
        else:
            item = CalculationRecord(company_id=company.id, employee_id=key, calculation_type="suite_salary",
                reference_period=period, input_json=json.dumps(data, ensure_ascii=False),
                result_json=json.dumps(result, ensure_ascii=False), status="Borrador", amount=result["net"],
                source=SOURCE, created_by=user.full_name)
            db.add(item)
            db.flush()
            if old:
                old.status = "Rectificado"
                core.write_audit(db, user, "rectificar_salario_mensual", "liquidacion", str(old.id),
                                 f"Conservado como antecedente del borrador #{item.id}.")
            event = "preparar_salario_mensual"
        core.write_audit(db, user, event, "liquidacion", str(item.id),
                         f"Empresa {company.id} · {period} · legajo {key} · {result[TAG]['sources']}")
        saved.append(item.id)
    db.commit()
    return saved


def linked_line(db, employee, record):
    """Project an already approved receipt into one payroll line without recalculation."""
    from .approved_salary_import import _professional_line
    from .payroll_automatic_adjustments import PREFIX
    from .salary_reconciliation import AUTOMATION_NOTE
    if record.status not in APPROVED:
        raise ValueError(f"Revisá y aprobá el borrador salarial #{record.id} antes de crear la nómina.")
    data, result = object_json(record.input_json), object_json(record.result_json)
    if (employee.id != record.employee_id or employee.company_id != record.company_id
            or record.reference_period != data.get("month") or result.get("net") != record.amount):
        raise ValueError("La empresa, el funcionario, el mes o el importe del recibo no coinciden.")
    nov = salary_novelties(db, employee.company_id, employee.id, record.reference_period, data["pay_basis"])
    verify_source(db, employee, data, result, nov)
    errors = []
    line, breakdown = _professional_line(record, data, result, errors, for_export=True)
    if errors:
        raise ValueError(" ".join(errors))
    values = vars(line).copy()
    vacation = values.pop("vacation_offset")
    credit = int(data.get("vacation_ips_withheld") or 0)
    if values["other_discount"] or vacation != int(data.get("vacation_paid_offset") or 0):
        raise ValueError("Conciliá los descuentos del recibo antes de generar la nómina.")
    values.update(employee_id=employee.id, other_discount=vacation,
                  ips_basis_note=f"{AUTOMATION_NOTE}{record.id} · {data['days_paid']} días remunerados",
                  other_discount_note=f"{PREFIX}{calculation_fingerprint(record)}:{vacation}:{line.advances}:0:{credit}")
    if (line.gross != sum(values[k] for k in ("base_salary", "overtime", "commissions", "bonuses", "other_income"))
            or line.ips_employee + line.advances + vacation != line.total_discounts
            or line.gross - line.total_discounts != record.amount):
        raise ValueError("El desglose del salario no coincide con su neto.")
    detail = dict(night_surcharge=0, holidays=0, family_allowance=0, vacation_pay=0, other_income_detail=0,
                  period_start=date.fromisoformat(data["period_start"]), period_end=date.fromisoformat(data["period_end"]),
                  days_worked=int(data["days_worked"]), hours_worked=Decimal(data["hours_worked"]),
                  days_paid=int(data["days_paid"]), payment_method=data["payment_method"],
                  employer_ips=result.get("employer_contribution") or 0, pieces_or_tasks=0,
                  overtime_day=breakdown["overtime_day"], overtime_night=breakdown["overtime_night"])
    return values, detail, Decimal(data["employer_rate"]) if employee.ips_contributor else Decimal(0)


def consolidate(db, user, company, period, expected_net):
    """Create only the reviewed draft, without applying exits or recalculating other employees."""
    from .approved_salary_import import salary_export_employee_eligible
    workers, records, _, guards, blocked = roster(db, company.id, period)
    if not workers or guards:
        raise ValueError("La nómina o el período cambiaron. Actualizá el mes.")
    lines = []
    for worker in workers:
        items = records[worker.id]
        if len(items) != 1 or blocked[worker.id] or not auto_record(items[0]):
            raise ValueError("Cambió el grupo de recibos aprobados. Actualizá el mes.")
        values, detail, _ = linked_line(db, worker, items[0])
        lines.append((worker, values, detail, object_json(items[0].result_json).get("employment_period_id")))
    if sum(values["net"] for _, values, _, _ in lines) != expected_net:
        raise ValueError("Cambió el total neto de los salarios. Actualizá el mes.")
    payroll = Payroll(company_id=company.id, period=period, created_by=user.email,
                      notes="Consolidación de recibos mensuales aprobados. Sin nuevo pago.")
    db.add(payroll)
    db.flush()
    for worker, values, detail, link_id in lines:
        line = PayrollLine(payroll_id=payroll.id, **values)
        db.add(line)
        db.flush()
        db.add(PayrollComplianceDetail(payroll_line_id=line.id, **detail))
        # As in the standard payroll, these are internal pending events, never a submission.
        for authority, event in (("REI", "Declaración salarial"), ("REOP", "Liquidación salarial")):
            if not salary_export_employee_eligible(worker, authority):
                continue
            payload = dict(payroll_id=payroll.id, period=period, gross=line.gross)
            if authority == "REOP":
                payload.update(net=line.net)
            if link_id:
                payload.update(employment_period_id=link_id)
            core.ensure_compliance_event(db, company_id=company.id, employee_id=worker.id, branch_id=worker.branch_id,
                authority=authority, event_type=event, event_date=bounds(period)[1], due_date=None, payload=payload,
                created_by=user.email, source_key=f"payroll:{payroll.id}:employee:{worker.id}:{authority.lower()}")
    db.flush()
    core.recalculate_payroll(db, payroll)
    core.write_audit(db, user, "crear", "liquidacion_mensual", str(payroll.id), f"{company.id} / {period}")
    db.commit()
    return payroll.id
