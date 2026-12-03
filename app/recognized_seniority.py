"""Restricted adapter for monetary calculations; never assumes continuity."""
from sqlalchemy import select
from .models import EmployeeExit, FinalSettlement, CalculationRecord
from .salary_data import calculation_fingerprint, object_json, APPROVED
from .final_settlement_snapshot import validate_snapshot


def verify_monetary_seniority(db, employee, selected, periods, data):
    if selected.seniority_from == selected.admission_date:
        return None
    if selected.seniority_from is None or selected.seniority_from > selected.admission_date:
        raise ValueError("Falta antigüedad jurídica reconocida válida.")
    if (data.get("seniority_reviewed")!="on" or
            not 12<=len(str(data.get("seniority_review_reason") or "").strip())<=500):
        raise ValueError("Documentá la revisión jurídica y de pagos previos para aplicar antigüedad reconocida.")
    if (data.get("vacation_balance_confirmed")=="on" or
            data.get("annual_origin") not in (None,"","manual") or
            data.get("average_origin") not in (None,"","manual")):
        raise ValueError("La continuidad exige conciliación manual de vacaciones y remuneraciones.")
    earlier=sorted((p for p in periods if p.id!=selected.id and p.status=="Cerrado"),
                   key=lambda p:p.admission_date)
    if not earlier or selected.seniority_from!=earlier[0].admission_date:
        raise ValueError("La fecha reconocida no coincide con el inicio del historial efectivo documentado.")
    # Only the narrow scenario without previously paid indemnities is
    # supported. Any previous special compensation remains a manual case.
    evidence=[]
    previous_end=None
    for p in earlier:
        if (not p.termination_date or p.termination_date>=selected.admission_date
                or previous_end is not None and p.admission_date<=previous_end):
            raise ValueError("Hay vínculos anteriores incompatibles.")
        previous_end=p.termination_date
        exit_record=db.get(EmployeeExit,p.employee_exit_id)
        if (not exit_record or exit_record.employee_id!=employee.id
                or exit_record.company_id!=employee.company_id
                or exit_record.status!="Efectivo" or exit_record.reason!="resignation"
                or exit_record.effective_date!=p.termination_date):
            raise ValueError("Solo se admite esta vía cuando los egresos anteriores fueron renuncias documentadas.")
        settlement=db.scalar(select(FinalSettlement).where(
            FinalSettlement.employee_exit_id==p.employee_exit_id,
            FinalSettlement.employee_id==employee.id,FinalSettlement.company_id==employee.company_id))
        if (not settlement or settlement.status!="Pagada"
                or settlement.payment_amount!=settlement.approved_amount
                or not settlement.payment_date or not settlement.receipt_document_id):
            raise ValueError("Falta liquidación anterior pagada con comprobante.")
        item=db.get(CalculationRecord,settlement.calculation_record_id)
        if (not item or item.employee_id!=employee.id or item.company_id!=employee.company_id
                or item.status not in APPROVED or item.calculation_type!="suite_settlement"
                or item.amount!=settlement.approved_amount):
            raise ValueError("No se pudo verificar el cálculo anterior.")
        inputs,result=object_json(item.input_json),object_json(item.result_json)
        validate_snapshot(item,result)
        if (result.get("partial") or inputs.get("reason")!="resignation"
                or inputs.get("start_date")!=p.admission_date.isoformat()
                or inputs.get("end_date")!=p.termination_date.isoformat()
                or any("indemniz" in str(row.get("label","")).casefold() or
                       "preaviso" in str(row.get("label","")).casefold() for row in result["earnings"])):
            raise ValueError("El cálculo anterior exige revisar compensaciones ya abonadas.")
        evidence.append(dict(period_id=p.id,settlement_id=settlement.id,
            calculation_id=item.id,fingerprint=calculation_fingerprint(item),
            payment_amount=settlement.payment_amount,payment_date=settlement.payment_date.isoformat(),
            receipt_document_id=settlement.receipt_document_id))
    return dict(period_id=selected.id,recognized_start=selected.seniority_from.isoformat(),
        previous_payments=evidence,reason=str(data["seniority_review_reason"]).strip())
