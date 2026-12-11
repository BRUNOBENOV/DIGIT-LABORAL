"""Remove unused operational vacation movements from the active ledger without deleting evidence."""
from sqlalchemy import select
from .models import ComplianceEvent
from .vacation_integration import is_integrated


def cancellation_reason(item, today):
    if item.status not in {"Pendiente", "Aprobada"}:
        return "Solo se pueden retirar movimientos pendientes o aprobados sin goce."
    if item.used_days or item.paid_amount is not None or item.payment_date or is_integrated(item):
        return "Existe goce, pago o respaldo histórico; requiere conciliación."
    if item.status == "Aprobada" and (not item.start_date or item.start_date <= today):
        return "El goce aprobado ya comenzó o no tiene fecha verificable; requiere conciliación."
    return ""


def cancel_unused(db, item, today):
    reason = cancellation_reason(item, today)
    if reason:
        raise ValueError(reason)
    events = list(db.scalars(select(ComplianceEvent).where(
        ComplianceEvent.employee_id == item.employee_id,
        ComplianceEvent.company_id == item.employee.company_id,
        ComplianceEvent.authority == "REOP",
        ComplianceEvent.source_key == f"vacation:{item.id}:reop"
    ).with_for_update()))
    if any(e.status not in {"Borrador","Anulado"} or e.external_reference or e.submitted_at or e.receipt_storage_key or e.batch_id for e in events):
        raise ValueError("Existe una comunicación REOP procesada; requiere rectificación.")
    for event in events:
        event.status = "Anulado"
    item.status = "Cancelada"
    return events
