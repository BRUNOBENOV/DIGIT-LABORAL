"""A single read-only projection of the persisted final settlement.

Do not call the calculator on reprints. Workflow metadata is independent of
the financial snapshot. A document is not evidence of payment by itself.
"""
from copy import deepcopy
import json

from sqlalchemy import select

from .models import FinalSettlement

APPROVED = {"Aprobado", "Validado"}


def validate_snapshot(item, result):
    if not isinstance(result, dict) or result.get("kind") != "settlement":
        raise ValueError("El registro no contiene una liquidación final profesional.")
    for key in ("gross", "discounts", "net"):
        if type(result.get(key)) is not int or result[key] < 0:
            raise ValueError("Importe guardado inválido: " + key)
    for key,total in (("earnings","gross"),("deductions","discounts")):
        rows=result.get(key)
        if not isinstance(rows,list) or any(not isinstance(row,dict) or type(row.get("amount")) is not int or row["amount"]<0 for row in rows):
            raise ValueError("Conceptos guardados inválidos.")
        if sum(row["amount"] for row in rows)!=result[total]:
            raise ValueError("Los conceptos no coinciden con el total guardado.")
    if result["gross"]-result["discounts"]!=result["net"] or result["net"]!=item.amount:
        raise ValueError("El neto no coincide con el importe guardado.")


def settlement_document(db,item):
    try:
        raw=json.loads(item.result_json)
    except (TypeError,ValueError) as exc:
        raise ValueError("El cálculo no contiene datos legibles.") from exc
    validate_snapshot(item,raw)
    result=deepcopy(raw)
    workflow=db.scalar(select(FinalSettlement).where(
        FinalSettlement.calculation_record_id==item.id,
        FinalSettlement.company_id==item.company_id,
        FinalSettlement.employee_id==item.employee_id))
    state=item.status
    details={"calculation_id":item.id,"state":state,"workflow_id":None,
             "approved_amount":None,"payment_amount":None,"payment_date":None}
    if workflow:
        details["workflow_id"]=workflow.id
        state=workflow.status
        if state in {"Aprobada","Pagada"}:
            if workflow.approved_amount!=item.amount or item.status not in APPROVED or raw.get("partial"):
                raise ValueError("El procedimiento aprobado no coincide con el cálculo guardado.")
            details["approved_amount"]=workflow.approved_amount
        if state=="Pagada":
            if (workflow.payment_amount!=workflow.approved_amount or
                not workflow.payment_date or not workflow.receipt_document_id):
                raise ValueError("El procedimiento pagado carece de respaldo o importe coincidente.")
            details["payment_amount"]=workflow.payment_amount
            details["payment_date"]=workflow.payment_date.strftime("%d/%m/%Y")
            details["payment_method"]=workflow.payment_method
    elif state in APPROVED and not raw.get("partial"):
        details["approved_amount"]=item.amount
    details["state"]=state
    result["document_state"]=details
    result["status"]=f"Registro #{item.id} · {state} · no acredita firma ni pago por sí solo"
    return result
