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


def collective_hash(db,batch,item):
    from .collective_rectification_scope import verified_collective_scope
    if not (batch and batch.company_id==item.company_id and batch.period==item.reference_period
            and batch.calculation_record_id is None and batch.authority in ("REOP","REI")
            and batch.status in ("Presentado","Aceptado")
            and (batch.submitted_at or batch.external_reference)
            and (batch.receipt_bytes or batch.receipt_storage_key)):
        raise ValueError("Falta presentación colectiva acreditada.")
    return verified_collective_scope(db,batch,item,original_snapshot(item))


def eligible_case_batch(db,batch,item):
    if eligible_batch(batch,item):
        return True
    try:
        return bool(collective_hash(db,batch,item))
    except ValueError:
        return False


def create_case(db, *, item_id, batch_id, allowed_company_ids, proposed, reason, actor):
    item = db.scalar(select(CalculationRecord).where(
        CalculationRecord.id == item_id,
        CalculationRecord.company_id.in_(allowed_company_ids)).with_for_update())
    if not item or not item.employee_id or item.status not in APPROVED or item.calculation_type not in SALARY_TYPES:
        raise ValueError("Recibo salarial aprobado no encontrado.")
    batch = db.scalar(select(IntegrationBatch).where(IntegrationBatch.id == batch_id).with_for_update())
    batch_fingerprint=""
    if not eligible_batch(batch,item):
        batch_fingerprint=collective_hash(db,batch,item)
        if not batch_fingerprint:
            raise ValueError("El funcionario no figura en el lote colectivo original.")
    reason = str(reason or "").strip()
    if not 12 <= len(reason) <= 500:
        raise ValueError("Documentá el motivo (12 a 500 caracteres).")
    original = original_snapshot(item)
    proposed = money_snapshot(proposed)
    if original == proposed:
        raise ValueError("No existe diferencia de importes que rectificar.")
    if db.scalar(select(ExternalSalaryRectification.id).where(
        ExternalSalaryRectification.original_batch_id == batch.id,
        ExternalSalaryRectification.calculation_record_id == item.id)) is not None:
        raise ValueError("Ya existe un expediente para esta presentación.")
    case = ExternalSalaryRectification(company_id=item.company_id,
        calculation_record_id=item.id, original_batch_id=batch.id, authority=batch.authority,
        period=item.reference_period, original_fingerprint=calculation_fingerprint(item),
        original_batch_fingerprint=batch_fingerprint,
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
    if not item or item.company_id != case.company_id or calculation_fingerprint(item)!=case.original_fingerprint:
        raise ValueError("La evidencia original cambió; requiere revisión.")
    if (case.original_batch_fingerprint and collective_hash(db,batch,item)!=case.original_batch_fingerprint) or (not case.original_batch_fingerprint and not eligible_batch(batch,item)):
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


def verify_external_replacement(db, origin, target_inputs, target_result):
    """Authorize the exact accepted same-month correction of attributed declarations.

    Unattributed collective batches and existing payroll lines require separate reconciliation;
    evidence is never treated as permission to submit a second declaration.
    """
    from types import SimpleNamespace
    from sqlalchemy import or_
    from .models import Payroll, PayrollLine
    from .salary_data import approved_salary
    if origin.status not in APPROVED or target_result.get("kind")!="salary" or target_result.get("partial"):
        raise ValueError("La sustitución exige un recibo original aprobado y un cálculo completo.")
    current=approved_salary(db,origin.company_id,origin.employee_id,origin.reference_period)
    if current is None or current.id!=origin.id:
        raise ValueError("El recibo original ya no es la aprobación vigente.")
    if db.scalar(select(PayrollLine.id).join(Payroll).where(
        Payroll.company_id==origin.company_id,Payroll.period==origin.reference_period,
        PayrollLine.employee_id==origin.employee_id).limit(1)) is not None:
        raise ValueError("Existe una nómina del funcionario para el mes; requiere rectificación independiente.")
    target=SimpleNamespace(calculation_type="suite_salary",input_json=json.dumps(target_inputs),
        result_json=json.dumps(target_result),amount=target_result.get("net"))
    expected=original_snapshot(target)
    original=original_snapshot(origin)
    batches=list(db.scalars(select(IntegrationBatch).where(
        IntegrationBatch.company_id==origin.company_id,
        IntegrationBatch.period==origin.reference_period,
        IntegrationBatch.authority.in_(("REOP","REI")),
        or_(IntegrationBatch.status.in_(("Presentado","Aceptado")),
            IntegrationBatch.submitted_at.is_not(None),
            IntegrationBatch.receipt_storage_key!="",
            IntegrationBatch.receipt_bytes.is_not(None))).with_for_update()))
    evidence=[]
    for batch in batches:
        collective_fingerprint=""
        if batch.calculation_record_id is None:
            collective_fingerprint=collective_hash(db,batch,origin)
            if collective_fingerprint is None:
                continue
        elif batch.calculation_record_id!=origin.id:
            other=db.get(CalculationRecord,batch.calculation_record_id) if batch.calculation_record_id else None
            if other and other.company_id==origin.company_id and other.employee_id!=origin.employee_id:
                continue
            raise ValueError("Existe un lote colectivo o de otra versión del recibo; requiere conciliación independiente.")
        if not collective_fingerprint and not eligible_batch(batch,origin):
            raise ValueError("Falta identificar una presentación original acreditada.")
        case=db.scalar(select(ExternalSalaryRectification).where(
            ExternalSalaryRectification.original_batch_id==batch.id,
            ExternalSalaryRectification.company_id==origin.company_id,
            ExternalSalaryRectification.calculation_record_id==origin.id).with_for_update())
        if (not case or case.status!="Aceptada" or case.authority!=batch.authority
                or case.period!=origin.reference_period
                or case.original_fingerprint!=calculation_fingerprint(origin)
                or case.original_batch_fingerprint!=collective_fingerprint
                or object_json(case.original_json)!=original or object_json(case.proposed_json)!=expected
                or not case.external_reference or not case.official_date or not case.receipt_bytes
                or sha256(case.receipt_bytes).hexdigest()!=case.receipt_sha256):
            raise ValueError("Falta rectificación externa aceptada con importes coincidentes para "+batch.authority+".")
        evidence.append(dict(case_id=case.id,batch_id=batch.id,authority=case.authority,
            receipt_sha256=case.receipt_sha256,reference=case.external_reference,
            **({"original_batch_fingerprint":collective_fingerprint} if collective_fingerprint else {})))
    if not evidence:
        raise ValueError("No se encontró evidencia de rectificación externa aceptada.")
    return sorted(evidence,key=lambda row:row["batch_id"])
