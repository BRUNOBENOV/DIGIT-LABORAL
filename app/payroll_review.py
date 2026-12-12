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
    mixed_links = {}
    mixed_allocations = {}
    ids = [line.employee_id for line in lines]
    if not ids:
        return dict(issues={}, conflicts=[], sources={}, pending=0, mixed_links={})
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
    attendance_operations = set()
    for op in operations:
        if op.operation_type == "advance":
            payload = object_json(op.payload_json)
            if payload.get("deduction_period") != payroll.period and not (
                not payload.get("deduction_period") and op.effective_date >= start
            ):
                continue
            if op.status not in {"Pendiente","Entregado"}:
                continue
        counts[op.employee_id] += 1
        if op.operation_type != 'advance':
            attendance_operations.add(op.employee_id)
    vacation_ids = set(db.scalars(select(Vacation.employee_id).where(
        Vacation.employee_id.in_(ids), Vacation.start_date <= end,
        Vacation.end_date >= start, Vacation.status.in_(("Pendiente", "Aprobada", "Completada")))))
    from .models import EmploymentPeriod, EmploymentPayrollReconciliation
    from .payroll_period_reconciliation import payroll_snapshot, validate_saved_allocation
    from .employment_period_service import payroll_period_intersections
    from .partial_month_salary import partial_payroll_issue
    from .mixed_payroll_draft import is_mixed_line, verify_mixed_line
    period_groups=defaultdict(list)
    for period in db.scalars(select(EmploymentPeriod).where(EmploymentPeriod.employee_id.in_(ids))):
        period_groups[period.employee_id].append(period)
    reconciliations = {}
    if payroll.status == "Cerrada":
        reconciliations = {r.payroll_line_id: r for r in db.scalars(
            select(EmploymentPayrollReconciliation).where(
                EmploymentPayrollReconciliation.payroll_line_id.in_([line.id for line in lines])))}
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
        if payroll.status!="Cerrada" and (employee.id in vacation_ids or counts[employee.id] or str(line.other_discount_note or "").startswith("DL-AUTO:")):
            from .vacation_payment_offset import salary_offsets
            from .payroll_automatic_adjustments import verify_line, vacation_discount, marker
            try:
                verify_line(db,payroll,line)
                offsets=salary_offsets(db,employee,payroll.period) if employee.id in vacation_ids else []
                if offsets and sum(x["amount"] for x in offsets)!=vacation_discount(line):
                    conflicts.add(line.id)
                    messages.append("Pago vacacional a cuenta pendiente de conciliación de nómina.")
                elif marker(line):
                    messages.append("Descuentos conciliados automáticamente con los movimientos de origen.")
            except (ValueError,TypeError) as exc:
                conflicts.add(line.id)
                messages.append(str(exc))
        item = selected.get(employee.id)
        periods = period_groups.get(employee.id, [])
        if payroll.status == "Cerrada":
            saved = reconciliations.get(line.id)
            try:
                intersections = payroll_period_intersections(periods,start,end)
                if len(intersections)>1 or saved:
                    state = "Pendiente"
                    if saved:
                        snapshot = payroll_snapshot(line,payroll)
                        if object_json(saved.snapshot_json) != snapshot:
                            raise ValueError("La nómina original cambió respecto del respaldo.")
                        import json
                        validate_saved_allocation(snapshot,json.loads(saved.allocations_json),intersections)
                        state = "Conciliada"
                    mixed_links[line.id] = dict(state=state,count=len(intersections))
                    if state == "Pendiente":
                        messages.append("Nómina histórica con varios vínculos: falta distribución documental.")
                    # A person-level receipt cannot verify a multi-link total.
                    continue
            except (ValueError,TypeError,KeyError,OverflowError) as exc:
                mixed_links[line.id] = dict(state="Revisión necesaria",count=0)
                messages.append("Conciliación de vínculos: "+str(exc))
                continue
        if payroll.status!="Cerrada" and is_mixed_line(line):
            try:
                allocations=verify_mixed_line(db,payroll,line,details.get(line.id),periods)
                mixed_allocations[line.id]=allocations
                mixed_links[line.id]=dict(state="Verificada",count=len(allocations))
                messages.append("Importes conciliados con recibos por vínculo; no emitir un segundo pago ni exportar como línea única.")
            except (ValueError,TypeError,KeyError,ArithmeticError) as exc:
                conflicts.add(line.id)
                mixed_links[line.id]=dict(state="Revisión necesaria",count=0)
                messages.append(str(exc))
            continue
        if payroll.status!="Cerrada" and sum(p.status in {"Vigente","Cerrado"} for p in periods)>1:
            try:
                intersections=payroll_period_intersections(periods,start,end)
                if len(intersections)!=1:
                    raise ValueError("La línea requiere conciliación de múltiples vínculos.")
                period=next(p for p in periods if p.id==intersections[0]["employment_period_id"])
                if period.admission_date!=employee.admission_date:
                    raise ValueError("La nómina histórica requiere conciliación independiente.")
                issue=partial_payroll_issue(period,start,end,line,details.get(line.id),item)
                if issue:
                    conflicts.add(line.id)
                    messages.append(issue)
            except ValueError as exc:
                conflicts.add(line.id)
                messages.append(str(exc))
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
                pending=sum(bool(messages) for messages in issues.values()), mixed_links=mixed_links, mixed_allocations=mixed_allocations,
                attendance_review=attendance_operations | vacation_ids, vacation_only=vacation_ids-attendance_operations)
