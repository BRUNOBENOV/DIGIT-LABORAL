"""Prepare documented annual bonus payments for the REOP aguinaldo workflow.

No submission or external validation is inferred from this read-only view.
"""
from collections import Counter
from sqlalchemy import select, func
import re

from .models import Aguinaldo, AguinaldoReceiptDetail, CalculationRecord, Employee
from .aguinaldo_receipt_service import AGUINALDO_CALC_TYPES, receipt_model
from .official_salary_import import _patronal


def prepare_rows(db, company, year, today, employee_id=None):
    annual = select(Aguinaldo, Employee).join(Employee, Employee.id == Aguinaldo.employee_id).where(
        Employee.company_id == company.id, Aguinaldo.year == year)
    calc = select(CalculationRecord, Employee).join(Employee, Employee.id == CalculationRecord.employee_id).where(
        Employee.company_id == company.id, CalculationRecord.company_id == company.id,
        CalculationRecord.calculation_type.in_(AGUINALDO_CALC_TYPES),
        func.substr(CalculationRecord.reference_period, 1, 4) == str(year))
    if employee_id is not None:
        annual = annual.where(Employee.id == employee_id)
        calc = calc.where(Employee.id == employee_id)
    records = [(kind, item, employee) for kind, query in (("registro", annual), ("calculo", calc))
               for item, employee in db.execute(query) if (item.status or "").lower() != "anulado"]
    payments = {(p.source_kind,p.source_id,p.employee_id):p for p in db.scalars(
        select(AguinaldoReceiptDetail).where(AguinaldoReceiptDetail.company_id == company.id))}
    approved = Counter(employee.id for _,item,employee in records if item.status in {"Aprobado","Pagado"})
    rows = []
    for kind,item,employee in records:
        detail = payments.get((kind,item.id,employee.id))
        model = receipt_model(item, employee, company, kind, detail)
        patronal = _patronal(db, company, employee, "REOP")
        ci = str(employee.document_number or "").strip()
        issues = []
        if model["status"] not in {"Aprobado","Pagado"}:
            issues.append("Liquidación no aprobada")
        if approved[employee.id] > 1:
            issues.append("Más de un aguinaldo aprobado del ejercicio; conciliar")
        if not re.fullmatch(r"[0-9]{1,20}",patronal):
            issues.append("Patronal REOP no válida")
        if not re.fullmatch(r"[0-9]+",ci):
            issues.append("Verificar documento del trabajador")
        if model["amount"] <= 0:
            issues.append("Importe no positivo")
        if not model["has_payment_data"] or model["payment_date"] > today:
            issues.append("Falta fecha y forma de pago reales")
        rows.append({**model,"patronal":patronal,"issues":issues})
    # Also reject repeated CI in different legajos of the same patronal/year.
    identities = Counter((r["patronal"],r["employee_ci"]) for r in rows if not r["issues"])
    for row in rows:
        if not row["issues"] and identities[(row["patronal"],row["employee_ci"])]>1:
            row["issues"].append("Documento repetido en la misma patronal")
        row["ready"] = not row["issues"]
    return sorted(rows,key=lambda r:(r["patronal"],r["employee_name"],r["source_kind"],r["id"]))
