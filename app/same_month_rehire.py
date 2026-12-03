"""Restricted same-month rehire: one prior paid segment, independent new link."""
from calendar import monthrange
from datetime import date
from decimal import Decimal
from sqlalchemy import select
from .models import CalculationRecord, FinalSettlement, Document
from .salary_data import APPROVED, salary_query, object_json, official_salary_period_submitted
from .partial_month_salary import approved_partial_payroll_values
from .final_settlement_snapshot import validate_snapshot


def prior_same_month(periods, proposed):
    month=proposed.admission_date.strftime("%Y-%m")
    return [p for p in periods if p.id!=proposed.id and p.status=="Cerrado"
            and p.termination_date and p.termination_date.strftime("%Y-%m")==month]


def verified_prior_receipt(db,employee,periods,proposed):
    prior=prior_same_month(periods,proposed)
    if not prior:
        return None
    if len(prior)!=1 or prior[0].termination_date>=proposed.admission_date:
        raise ValueError("Reingreso mixto con múltiples egresos o superposición; requiere revisión independiente.")
    old=prior[0]
    first=proposed.admission_date.replace(day=1)
    last=first.replace(day=monthrange(first.year,first.month)[1])
    month=first.strftime("%Y-%m")
    if official_salary_period_submitted(db,employee.company_id,month):
        raise ValueError("El mes mixto ya tiene presentación oficial; requiere conciliación externa.")
    records=list(db.scalars(salary_query(employee.company_id,month,employee.id)))
    if len(records)!=1 or records[0].status not in APPROVED:
        raise ValueError("Aprobá un único recibo salarial identificado del tramo anterior antes del reingreso.")
    receipt=records[0]
    approved_partial_payroll_values(old,employee,first,last,receipt)
    settlement=db.scalar(select(FinalSettlement).where(
        FinalSettlement.employee_exit_id==old.employee_exit_id,
        FinalSettlement.employee_id==employee.id,FinalSettlement.company_id==employee.company_id))
    if not settlement or settlement.status!="Pagada" or not settlement.payment_date or not settlement.receipt_document_id:
        raise ValueError("Acreditá la liquidación final pagada del tramo anterior antes del reingreso mixto.")
    document=db.get(Document,settlement.receipt_document_id)
    if not document or document.company_id!=employee.company_id or document.employee_id!=employee.id:
        raise ValueError("El comprobante de pago del egreso no pertenece al funcionario.")
    item=db.get(CalculationRecord,settlement.calculation_record_id)
    if (not item or item.company_id!=employee.company_id or item.employee_id!=employee.id
            or item.calculation_type!="suite_settlement" or item.status not in APPROVED
            or item.amount!=settlement.approved_amount or item.amount!=settlement.payment_amount):
        raise ValueError("La liquidación final anterior no está conciliada.")
    result=object_json(item.result_json)
    inputs=object_json(item.input_json)
    validate_snapshot(item,result)
    if (result.get("partial") or inputs.get("end_date")!=old.termination_date.isoformat()
            or inputs.get("start_date")!=old.admission_date.isoformat()
            or Decimal(str(inputs.get("days_paid") or "0"))!=0
            or any(row["amount"] and not str(row.get("label","")).casefold().startswith(
                ("vacaciones","aguinaldo","indemnización")) for row in result["earnings"])):
        raise ValueError("El egreso contiene salarios u otros conceptos que podrían duplicarse; conciliá antes del alta.")
    return receipt


def needs_partial_evidence(periods, selected, first, last):
    if selected is None:
        return False
    effective=[p for p in periods if p.status in {"Vigente","Cerrado"}]
    return len(effective)>1 or any(
        p.status=="Preparado" and first<=p.admission_date<=last
        and selected.status=="Cerrado" and selected.termination_date
        and first<=selected.termination_date<p.admission_date for p in periods)


def mixed_month_context(periods,first,last):
    from .employment_period_service import payroll_period_intersections
    effective=payroll_period_intersections(periods,first,last)
    return len(effective)>1 or bool(effective and any(p.status=="Preparado" and first<=p.admission_date<=last for p in periods))
