"""Internal, separately audited external rectification evidence; no portal writes."""
from datetime import date, datetime, UTC
from hashlib import sha256
import json
from sqlalchemy import select
from .models import CalculationRecord, IntegrationBatch, ExternalSalaryRectification
from .salary_data import APPROVED, SALARY_TYPES, calculation_fingerprint, object_json

FIELDS = ("gross", "ips_base", "ips_employee", "net")
MAX_AMOUNT = 2147483647


def money_snapshot(values):
    if not isinstance(values, dict) or any(type(values.get(k)) is not int or not 0 <= values[k] <= MAX_AMOUNT for k in FIELDS):
        raise ValueError("Ingresá los cuatro importes enteros y no negativos.")
    result = {k: values[k] for k in FIELDS}
    if result["ips_employee"] > result["ips_base"] or result["net"] > result["gross"]:
        raise ValueError("Los importes rectificados no concilian.")
    return result


def original_snapshot(item):
    inputs, result = object_json(item.input_json), object_json(item.result_json)
    from .approved_salary_import import _professional_line, _legacy_line
    errors = []
    if item.calculation_type == "suite_salary":
        line, _ = _professional_line(item, inputs, result, errors)
    else:
        line, _ = _legacy_line(item, inputs, result, errors)
    if errors or line.net != item.amount:
        raise ValueError("El recibo original requiere conciliación de conceptos.")
    return money_snapshot({k: getattr(line,k) for k in FIELDS})


def eligible_batch(batch, item):
    return bool(batch and batch.company_id == item.company_id
        and batch.calculation_record_id == item.id
        and batch.period == item.reference_period
        and batch.authority in ("REOP","REI")
        and batch.status in ("Presentado","Aceptado")
        and (batch.submitted_at or batch.external_reference)
        and (batch.receipt_bytes or batch.receipt_storage_key))


def create_case(db, *, item_id, batch_id, allowed_company_ids, proposed, reason, actor):
    item = db.scalar(select(CalculationRecord).where(
        CalculationRecord.id == item_id,
        CalculationRecord.company_id.in_(allowed_company_ids)).with_for_update())
    if not item or not item.employee_id or item.status not in APPROVED or item.calculation_type not in SALARY_TYPES:
        raise ValueError("Recibo salarial aprobado no encontrado.")
    batch = db.scalar(select(IntegrationBatch).where(IntegrationBatch.id == batch_id).with_for_update())
    if not eligible_batch(batch,item):
        raise ValueError("Seleccioná una presentación original del recibo con comprobante.")
    reason = str(reason or "").strip()
    if not 12 <= len(reason) <= 500:
        raise ValueError("Documentá el motivo (12 a 500 caracteres).")
    original = original_snapshot(item)
    proposed = money_snapshot(proposed)
    if original == proposed:
        raise ValueError("No existe diferencia de importes que rectificar.")
    if db.scalar(select(ExternalSalaryRectification.id).where(
        ExternalSalaryRectification.original_batch_id == batch.id)) is not None:
        raise ValueError("Ya existe un expediente para esta presentación.")
    case = ExternalSalaryRectification(company_id=item.company_id,
        calculation_record_id=item.id, original_batch_id=batch.id, authority=batch.authority,
        period=item.reference_period, original_fingerprint=calculation_fingerprint(item),
        original_json=json.dumps(original,sort_keys=True), proposed_json=json.dumps(proposed,sort_keys=True),
        reason=reason, status="Pendiente", created_by=actor)
    db.add(case)
    db.flush()
    return case


def record_outcome(db, *, case_id, item_id, allowed_company_ids, outcome, reference, official_date, evidence, actor, today):
    case = db.scalar(select(ExternalSalaryRectification).where(
        ExternalSalaryRectification.id==case_id,
        ExternalSalaryRectification.calculation_record_id==item_id,
        ExternalSalaryRectification.company_id.in_(allowed_company_ids)).with_for_update())
    if not case or case.status != "Pendiente":
        raise ValueError("Expediente pendiente no encontrado.")
    item = db.get(CalculationRecord, item_id)
    batch = db.get(IntegrationBatch, case.original_batch_id)
    if not item or item.company_id != case.company_id or not eligible_batch(batch,item) or calculation_fingerprint(item)!=case.original_fingerprint:
        raise ValueError("La evidencia original cambió; requiere revisión.")
    if outcome not in ("Aceptada", "Rechazada"):
        raise ValueError("Resultado externo inválido.")
    reference = str(reference or "").strip()
    if not 3 <= len(reference) <= 160 or not isinstance(official_date,date) or official_date>today:
        raise ValueError("Indicá una referencia y fecha oficial válidas.")
    if batch.submitted_at and official_date < batch.submitted_at.date():
        raise ValueError("La rectificación no puede preceder a la presentación original.")
    if not isinstance(evidence,bytes) or not 8 <= len(evidence) <= 5*1024*1024 or not evidence.startswith(b"%PDF-"):
        raise ValueError("Adjuntá un comprobante PDF de hasta 5 MB.")
    case.status = outcome
    case.external_reference=reference
    case.official_date=official_date
    case.receipt_bytes=evidence
    case.receipt_sha256=sha256(evidence).hexdigest()
    case.reviewed_by=actor
    case.reviewed_at=datetime.now(UTC)
    db.flush()
    return case
