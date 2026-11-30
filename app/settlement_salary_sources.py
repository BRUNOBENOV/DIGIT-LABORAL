"""Recibos salariales vigentes para el promedio y el aguinaldo del egreso."""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .aguinaldo_salary_evidence import settlement_salary_amount
from .models import CalculationRecord, Employee, SalaryImportDetail
from .salary_data import APPROVED, SALARY_TYPES, calculation_fingerprint, object_json, select_salary_versions


def saved_salaries(db: Session, employee: Employee, periods: list[str]) -> dict[str, CalculationRecord]:
    versions = defaultdict(list)
    records = db.scalars(
        select(CalculationRecord).where(
            CalculationRecord.company_id == employee.company_id,
            CalculationRecord.employee_id == employee.id,
            CalculationRecord.calculation_type.in_(SALARY_TYPES),
            CalculationRecord.reference_period.in_(periods),
        ).order_by(CalculationRecord.created_at.desc(), CalculationRecord.id.desc())
    )
    for record in records:
        versions[record.reference_period].append(record)
    return {period: select_salary_versions(rows)[employee.id] for period, rows in versions.items()}


def saved_salary_details(db: Session, company_id: int, records) -> dict[int, SalaryImportDetail]:
    ids = [record.id for record in records if record.status in APPROVED]
    if not ids:
        return {}
    return {
        detail.calculation_record_id: detail for detail in db.scalars(
            select(SalaryImportDetail).where(
                SalaryImportDetail.company_id == company_id,
                SalaryImportDetail.calculation_record_id.in_(ids),
            )
        )
    }


def apply_salary_record(
    row: dict, record: CalculationRecord, month_start: date, month_end: date,
    expected_start: date, expected_end: date, detail: SalaryImportDetail | None, *, monthly_only: bool = False,
) -> None:
    row.update(source="salary", calculation_id=record.id, source_hash=calculation_fingerprint(record),
               calculation_status=record.status)
    if record.status not in APPROVED:
        row["status"] = ("Liquidación salarial anulada o sustituida"
                         if record.status in {"Anulado", "Rectificado"}
                         else "Liquidación salarial pendiente de aprobación")
        return

    inputs, saved = object_json(record.input_json), object_json(record.result_json)
    if monthly_only and inputs.get("pay_basis") != "monthly":
        row["status"] = "Modalidad del recibo sin confirmar como mensual para este promedio"
        return
    if any(value and value != row["period"] for value in (
        inputs.get("month"), inputs.get("reference_period"), saved.get("period"),
    )):
        row["status"] = "El período guardado en el recibo no coincide"
        return
    explicit_start, explicit_end = inputs.get("period_start"), inputs.get("period_end")
    if detail and detail.source_sha256 == row["source_hash"] and detail.period_start and detail.period_end:
        source_start, source_end = detail.period_start.isoformat(), detail.period_end.isoformat()
    elif explicit_start or explicit_end:
        source_start, source_end = explicit_start, explicit_end
    else:
        source_start, source_end = month_start.isoformat(), month_end.isoformat()
    row.update(period_start=source_start, period_end=source_end)
    if source_start != expected_start.isoformat() or source_end != expected_end.isoformat():
        row["status"] = "El período no coincide con el intervalo devengado; revisar recibo"
        return

    remuneration, problem = settlement_salary_amount(record, inputs, saved)
    if problem:
        row["status"] = problem
    else:
        row.update(included=True, status="Liquidación salarial aprobada", remuneration=remuneration)
