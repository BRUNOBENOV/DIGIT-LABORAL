"""Read-only monthly payroll checks. Never infer payment or attendance."""
from collections import defaultdict
from datetime import date
from calendar import monthrange

from sqlalchemy import or_, select

from .models import LaborOperation, Vacation
from .salary_data import APPROVED, object_json, salary_query, select_salary_versions


def review_payroll(db, payroll, lines, details):
    year, month = map(int, payroll.period.split("-"))
    start = date(year, month, 1)
    end = date(year, month, monthrange(year, month)[1])
    issues = defaultdict(list)
    conflicts = set()
    sources = {}
    ids = [line.employee_id for line in lines]
    if not ids:
        return dict(issues={}, conflicts=[], sources={}, pending=0)
    selected = select_salary_versions(db.scalars(salary_query(payroll.company_id, payroll.period)))
    # Review only movements that intersect the payroll period. Advances can
    # be assigned to a later month; their explicit deduction period prevails.
    operations = db.execute(select(
        LaborOperation.employee_id, LaborOperation.operation_type,
        LaborOperation.effective_date, LaborOperation.end_date,
        LaborOperation.status, LaborOperation.payload_json,
    ).where(LaborOperation.company_id == payroll.company_id,
        LaborOperation.employee_id.in_(ids), LaborOperation.status != "Anulado",
        LaborOperation.effective_date <= end,
        or_(LaborOperation.operation_type == "advance",
            LaborOperation.end_date >= start,
            LaborOperation.end_date.is_(None) & (LaborOperation.effective_date >= start))))
    counts = defaultdict(int)
    for op in operations:
        if op.operation_type == "advance":
            payload = object_json(op.payload_json)
            if payload.get("deduction_period") != payroll.period and not (
                not payload.get("deduction_period") and op.effective_date >= start
            ):
                continue
            if op.status != "Pendiente":
                continue
        counts[op.employee_id] += 1
    vacation_ids = set(db.scalars(select(Vacation.employee_id).where(
        Vacation.employee_id.in_(ids), Vacation.start_date <= end,
        Vacation.end_date >= start, Vacation.status.in_(("Pendiente", "Aprobada", "Completada")))))
    for line in lines:
        employee = line.employee
        messages = issues[line.id]
        if employee.company_id != payroll.company_id:
            conflicts.add(line.id)
            messages.append("El legajo no corresponde a esta empresa.")
            continue
        if employee.admission_date > start or (employee.termination_date and employee.termination_date < end):
            messages.append("Vínculo parcial: verificar salario devengado y evitar duplicar liquidación final.")
        if not details.get(line.id):
            messages.append("Sin datos complementarios de asistencia y pago registrados.")
        if counts[employee.id] or employee.id in vacation_ids:
            messages.append("Hay novedades, anticipos o vacaciones del período. Revisar las fuentes antes del cierre.")
        item = selected.get(employee.id)
        if item is None or item.status not in APPROVED:
            continue
        result = object_json(item.result_json)
        gross = result.get("gross", result.get("gross_computable"))
        net = result.get("net", item.amount)
        discounts = result.get("discounts", result.get("total_discounts"))
        sources[line.id] = item.id
        # Compare exact stored whole amounts; never recalculate an approved
        # receipt or replace a payroll row on the basis of a legacy assumption.
        try:
            mismatch = ((gross is not None and int(gross) != line.gross)
                        or (net is not None and int(net) != line.net)
                        or (discounts is not None and int(discounts) != line.total_discounts))
        except (TypeError, ValueError, OverflowError):
            mismatch = True
        if mismatch:
            conflicts.add(line.id)
            messages.append("Liquidación individual aprobada con importes diferentes.")
        else:
            messages.append("Existe liquidación individual aprobada: no emitir un segundo pago.")
    return dict(issues=dict(issues), conflicts=sorted(conflicts), sources=sources,
                pending=sum(bool(messages) for messages in issues.values()))
