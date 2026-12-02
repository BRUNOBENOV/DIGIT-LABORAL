"""Exact, non-mutating allocation of an existing closed payroll across links."""
from calendar import monthrange
from datetime import date
import json

from sqlalchemy import select

from .employment_period_service import periods_for_employee, payroll_period_intersections
from .models import Employee, EmploymentPayrollReconciliation, Payroll, PayrollLine


FIELDS = ("gross", "ips_employee", "total_discounts", "net")
MAX_AMOUNT = 2_147_483_647


def payroll_snapshot(line, payroll):
    return dict(payroll_id=payroll.id, line_id=line.id, employee_id=line.employee_id,
                month=payroll.period, **{field: getattr(line, field) for field in FIELDS},
                ips_base=line.ips_base, ips_rate=str(line.ips_rate) if line.ips_rate is not None else None)


def eligible_intervals(db, employee, month):
    first = date.fromisoformat(month + "-01")
    last = first.replace(day=monthrange(first.year, first.month)[1])
    return payroll_period_intersections(periods_for_employee(db, employee.id), first, last)


def confirm_allocation(db, *, employee_id, allowed_company_ids, payroll_line_id,
                       allocations, reason, actor):
    """Closed amounts are the source of truth. No payroll edits or payments.

    Each effective interval must be represented exactly once. The user's
    documented allocations must reconcile with every stored aggregate.
    """
    employee = db.scalar(select(Employee).where(Employee.id == employee_id,
        Employee.company_id.in_(allowed_company_ids)).with_for_update())
    if employee is None:
        raise ValueError("Funcionario no encontrado.")
    line = db.scalar(select(PayrollLine).where(PayrollLine.id == payroll_line_id,
        PayrollLine.employee_id == employee.id))
    if line is None:
        raise ValueError("Línea de nómina no encontrada.")
    payroll = db.scalar(select(Payroll).where(Payroll.id == line.payroll_id,
        Payroll.company_id == employee.company_id).with_for_update().execution_options(populate_existing=True))
    if payroll is None or payroll.status != "Cerrada":
        raise ValueError("Solo se concilian importes fijados en una nómina cerrada.")
    db.refresh(line)
    intervals = eligible_intervals(db, employee, payroll.period)
    if len(intervals) < 2:
        raise ValueError("La nómina no contiene múltiples vínculos efectivos.")
    if not 12 <= len(reason.strip()) <= 500:
        raise ValueError("Documentá el respaldo de la distribución (12 a 500 caracteres).")
    if not isinstance(allocations, list) or len(allocations) != len(intervals):
        raise ValueError("Ingresá exactamente una distribución por vínculo.")
    expected = {x["employment_period_id"]: x for x in intervals}
    seen, rows = set(), []
    for item in allocations:
        if not isinstance(item, dict):
            raise ValueError("Distribución inválida.")
        key = item.get("employment_period_id")
        if type(key) is not int or key not in expected or key in seen:
            raise ValueError("Vínculo ajeno o duplicado en la distribución.")
        seen.add(key)
        row = {field: item.get(field) for field in FIELDS}
        if any(type(v) is not int or not 0 <= v <= MAX_AMOUNT for v in row.values()):
            raise ValueError("Los importes deben ser enteros no negativos.")
        if row["ips_employee"] > row["total_discounts"] or row["gross"] - row["total_discounts"] != row["net"]:
            raise ValueError("Los descuentos y el neto del tramo no coinciden.")
        interval = expected[key]
        rows.append(dict(employment_period_id=key, start=interval["start"].isoformat(),
                         end=interval["end"].isoformat(), **row))
    snapshot = payroll_snapshot(line, payroll)
    if any(sum(x[f] for x in rows) != snapshot[f] for f in FIELDS):
        raise ValueError("La suma de los tramos no coincide con los importes originales de la nómina.")
    if db.scalar(select(EmploymentPayrollReconciliation.id).where(
        EmploymentPayrollReconciliation.payroll_line_id == line.id)) is not None:
        raise ValueError("Esta línea ya fue conciliada; no se sustituye el respaldo anterior.")
    item = EmploymentPayrollReconciliation(payroll_line_id=line.id,
        snapshot_json=json.dumps(snapshot, sort_keys=True),
        allocations_json=json.dumps(rows, sort_keys=True),
        reason=reason.strip(), created_by=actor)
    db.add(item)
    db.flush()
    return item


def reconciliation_state(db, employee, line, payroll):
    intervals = eligible_intervals(db, employee, payroll.period)
    item = db.scalar(select(EmploymentPayrollReconciliation).where(
        EmploymentPayrollReconciliation.payroll_line_id == line.id))
    allocations = json.loads(item.allocations_json) if item else []
    valid = bool(item and json.loads(item.snapshot_json) == payroll_snapshot(line, payroll)
        and {(r["employment_period_id"], r["start"], r["end"]) for r in allocations} ==
        {(r["employment_period_id"], r["start"].isoformat(), r["end"].isoformat()) for r in intervals})
    return dict(line_id=line.id, intervals=intervals, allocations=allocations,
                confirmed=bool(item), valid=valid, reason=item.reason if item else "",
                can_confirm=payroll.status == "Cerrada" and len(intervals) >= 2 and not item,
                snapshot=payroll_snapshot(line, payroll))
