"""Compare REI declarations and protect previously recorded salaries.

Only values from the PDF are compared. A missing worker is an observation,
never a request to delete a salary or to terminate an employment period.
"""
from __future__ import annotations

import json
import re
from calendar import monthrange
from collections import defaultdict
from datetime import date
from hashlib import sha256

from sqlalchemy import or_, select, union_all

from .models import (
    CalculationRecord, ComplianceEvent, ExternalSalaryRectification, FinalSettlement,
    HistoricalMovReconciliation, IntegrationBatch, Payroll, PayrollLine, SalaryImportDetail,
)
from .portal_reconciliation import digits, rei_patronal_key
from .salary_data import (
    calculation_fingerprint, object_json, official_salary_period_submitted,
    validate_rectification_scope,
)

FIELDS = (
    ("days_ips", "days_ips", "Días IPS"),
    ("real", "salary_real_ips", "Salario real"),
    ("imponible", "salary_paid_ips", "Imponible IPS"),
    ("movement", "movement", "Movimiento"),
)


def differences(before, after):
    return [{"field": label, "before": before[key], "after": after[key]}
            for _, key, label in FIELDS if before[key] != after[key]]


def compare_files(previous, current):
    """The optional prior PDF describes the full roster, including unsaved rows."""
    old = {r["document"]: r for r in previous["rows"]}
    new = {r["document"]: r for r in current["rows"]}
    added, changed = [], []
    for doc, row in new.items():
        if doc not in old:
            added.append(row)
        elif changes := differences(old[doc], row):
            changed.append({"document": doc, "name": row["name"], "differences": changes})
    return {
        "plan_id": previous["plan_id"], "total": previous["total"],
        "delta": current["total"] - previous["total"],
        "added": added, "changed": changed, "missing": [old[d] for d in old if d not in new],
        "unchanged": len(new) - len(added) - len(changed),
    }


def stored_declaration(record, plan):
    """Older ordinary imports stored the document in the salary identity only."""
    saved = object_json(record.result_json)
    proof = saved.get("rei_pdf_evidence")
    if not isinstance(proof, dict):
        return None
    identity = saved.get("identity")
    ci = digits(identity.get("ci")) if isinstance(identity, dict) else ""
    document = proof.get("document", ci)
    if (not isinstance(document, str) or not re.fullmatch(r"[0-9]{4,15}", document)
            or (ci and ci != document) or proof.get("period") != plan["period"]
            or not rei_patronal_key(plan["patronal"])
            or rei_patronal_key(proof.get("patronal")) != rei_patronal_key(plan["patronal"])
            or not re.fullmatch(r"[0-9a-f]{64}", str(proof.get("sha256", "")))
            or not re.fullmatch(r"[0-9]+", str(proof.get("plan_id", "")))
            or any(type(proof.get(k)) is not int or proof[k] < 0 for k in ("days_ips", "real", "imponible"))
            or not 1 <= proof["days_ips"] <= 30 or proof.get("movement") not in ("NORMAL", "REPOSO")):
        return None
    return {"document": document, "plan_id": str(proof["plan_id"]), "sha256": proof["sha256"],
            **{key: proof[prior] for prior, key, _ in FIELDS}}


def existing_comparison(record, plan, row):
    comparison = {"record_id": record.id, "status": record.status, "differences": [],
                  "state": "unverified", "prior_plan": None}
    old = stored_declaration(record, plan)
    if not old or old["document"] != row["document"]:
        return comparison
    changes = differences(old, row)
    comparison.update(prior_plan=old["plan_id"], differences=changes, state="changed" if changes else "same")
    return comparison


def linked_documents(db, record_ids):
    """Fetch linked document types in one query for the lot."""
    from sqlalchemy import literal
    linked = defaultdict(list)
    if record_ids:
        references = (
            (IntegrationBatch, "Lote REI o REOP"), (ExternalSalaryRectification, "Rectificación externa"),
            (FinalSettlement, "Liquidación final"), (HistoricalMovReconciliation, "Conciliación histórica"),
            (SalaryImportDetail, "Anexo de asistencia"),
        )
        query = union_all(*(select(model.calculation_record_id, literal(label))
                            .where(model.calculation_record_id.in_(record_ids)) for model, label in references))
        for key, label in db.execute(query):
            if label not in linked[key]:
                linked[key].append(label)
    return linked


def period_protection(db, company_id, period, employee_ids):
    """A closed payroll protects even workers not present in its lines."""
    first = date.fromisoformat(period + "-01")
    last = first.replace(day=monthrange(first.year, first.month)[1])
    global_locks = []
    by_worker = defaultdict(list)
    if official_salary_period_submitted(db, company_id, period) or db.scalar(select(IntegrationBatch.id).where(
            IntegrationBatch.company_id == company_id, IntegrationBatch.period == period,
            IntegrationBatch.authority.in_(("REI", "REOP")), IntegrationBatch.external_reference != "",
        ).limit(1)):
        global_locks.append("Presentación o comprobante REI/REOP")
    payroll = db.scalar(select(Payroll).where(Payroll.company_id == company_id, Payroll.period == period))
    if payroll:
        if payroll.status == "Cerrada" or payroll.closed_at:
            global_locks.append(f"Nómina cerrada #{payroll.id}")
        else:
            for worker_id in db.scalars(select(PayrollLine.employee_id).where(
                    PayrollLine.payroll_id == payroll.id, PayrollLine.employee_id.in_(employee_ids))):
                by_worker[worker_id].append(f"Nómina #{payroll.id}")
    for worker_id, authority, event_id in db.execute(select(
            ComplianceEvent.employee_id, ComplianceEvent.authority, ComplianceEvent.id).where(
                ComplianceEvent.company_id == company_id, ComplianceEvent.employee_id.in_(employee_ids),
                ComplianceEvent.event_type.in_(("Liquidación salarial", "Declaración salarial")),
                ComplianceEvent.event_date.between(first, last),
                or_(ComplianceEvent.status.in_(("Exportado", "Presentado", "Aceptado", "Observado", "Rechazado")),
                    ComplianceEvent.batch_id.is_not(None), ComplianceEvent.submitted_at.is_not(None),
                    ComplianceEvent.external_reference != "", ComplianceEvent.receipt_storage_key != ""))):
        by_worker[worker_id].append(f"Comunicación {authority} #{event_id}")
    return global_locks, by_worker


def input_signature(inputs):
    return sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def replacement_issue(record):
    from .calculator_routes import SOURCE
    if record.status != "Borrador" or record.source != SOURCE or record.calculation_type != "suite_salary":
        return "Solo se pueden corregir en lote los borradores importados desde REI."
    inputs = object_json(record.input_json)
    saved = object_json(record.result_json)
    proof = saved.get("rei_pdf_evidence") or {}
    if (not isinstance(proof, dict) or inputs.get("kind") != "salary"
            or str(inputs.get("company_id")) != str(record.company_id)
            or str(inputs.get("employee_id")) != str(record.employee_id)
            or inputs.get("month") != record.reference_period or saved.get("period") != record.reference_period
            or str(proof.get("days_ips")) != str(inputs.get("days_paid"))
            or saved.get("gross") != proof.get("real") or saved.get("gross") != proof.get("imponible")
            or saved.get("net") != record.amount):
        return "Los importes o la identidad del borrador difieren del respaldo REI."
    if ("inputs_sha256" in proof and proof["inputs_sha256"] != input_signature(inputs)):
        return "Los datos del borrador cambiaron después de importar la planilla. Revisalo individualmente."
    if (record.notes or inputs.get("attendance_source_id") or inputs.get("attendance_override") == "on"
            or (inputs.get("forecast_prefilled") != "on" and inputs.get("novelties_attendance_confirmed") != "on")
            or inputs.get("payment_date") or saved.get("external_rectification_provenance")
            or saved.get("vacation_payment_provenance") or saved.get("advance_provenance")
            or (inputs.get("rectifies_record_id") and not saved.get("rei_draft_replacement"))):
        return "El borrador tiene ajustes, pagos o respaldos vinculados. Revisalo individualmente."
    return ""


def prepare_replacement(db, origin, item, data, result, plan):
    """Use only reconciled motor outputs. All amounts come from Digit, never from the browser."""
    if (item["review_notes"] or item["legajo_action"] or result.get("advance_provenance")
            or result.get("vacation_payment_provenance")):
        raise ValueError("Resolvé las novedades y los datos del legajo antes de rectificar el borrador.")
    validate_rectification_scope(db, origin, plan["period"], data, result)
    old = object_json(origin.input_json)
    # These fields are regenerated by the salary motor or describe prior revisions.
    generated = {"days_paid", "days_worked", "hours_worked", "salary", "novelties_applied",
                 "novelties_fingerprint", "auto_novelties_checked", "forecast_prefilled",
                 "year", "issued_date", "end_date", "rectifies_record_id", "rectification_reason"}
    if (digits(old.get("ci")) != item["document"]
            or (old.get("novelties_attendance_confirmed") == "on"
                and any(old.get(k) != data.get(k) for k in ("days_worked", "hours_worked", "novelties_fingerprint")))
            or any(old.get(key) != data.get(key) for key in (old.keys() | data.keys()) - generated)):
        raise ValueError("El borrador tiene datos o ajustes distintos. Revisá la rectificación individual.")
    comparison = item["existing_comparison"]
    item["replace_draft_id"] = origin.id
    item["previous_net"] = origin.amount
    data["rectifies_record_id"] = str(origin.id)
    data["rectification_reason"] = f'Actualización por planilla REI {plan["plan_id"]}'
    result["rei_draft_replacement"] = {
        "record_id": origin.id, "fingerprint": calculation_fingerprint(origin),
        "previous_plan": comparison["prior_plan"], "differences": comparison["differences"],
        "previous_net": origin.amount,
    }
    result["notes"].append(f"Rectificación REI del borrador #{origin.id}. Se conserva el original.")


def verify_replacement_origin(db, worker, inputs, saved):
    """A corrected receipt must still match its original at approval and export."""
    change = saved["rei_draft_replacement"]
    proof = saved.get("rei_pdf_evidence") or {}
    if (not isinstance(change, dict) or type(change.get("record_id")) is not int
            or inputs.get("rectifies_record_id") != str(change["record_id"])
            or not proof.get("reconciliation") or proof.get("inputs_sha256") != input_signature(inputs)):
        raise ValueError("Los datos de la rectificación REI cambiaron. Revisá el borrador.")
    origin = db.get(CalculationRecord, change["record_id"])
    if (not origin or origin.status != "Rectificado" or origin.company_id != worker.company_id
            or origin.employee_id != worker.id or origin.reference_period != inputs.get("month")
            or origin.calculation_type != "suite_salary" or origin.amount != change.get("previous_net")
            or calculation_fingerprint(origin) != change.get("fingerprint")):
        raise ValueError("El comprobante original de la rectificación REI cambió. Revisá el historial.")


def check_pending_replacement(db, original):
    from .salary_data import PENDING, salary_query
    query = salary_query(original.company_id, original.reference_period, original.employee_id).where(
        CalculationRecord.status.in_(PENDING), CalculationRecord.id > original.id,
        CalculationRecord.result_json.contains('"rei_draft_replacement"'))
    for row in db.scalars(query):
        revision = object_json(row.result_json).get("rei_draft_replacement")
        if isinstance(revision, dict) and revision.get("record_id") == original.id:
            raise ValueError(f"Revisá y aprobá la rectificación REI #{row.id} antes de crear la nómina.")


def selected_records(raw, ready):
    """Opt in to each substitution. A normal save can only create new drafts."""
    try:
        if len(raw) > 12000:
            raise ValueError
        values = json.loads(raw)
        if (not isinstance(values, list) or len(values) > 500
                or any(type(v) is not int or v <= 0 for v in values) or len(set(values)) != len(values)):
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError("Selección de borradores inválida.") from None
    eligible = {row["replace_draft_id"] for row in ready if row.get("replace_draft_id")}
    if not set(values) <= eligible:
        raise ValueError("La selección no coincide con los borradores corregibles. Analizá nuevamente.")
    return set(values)


def missing_records(db, company_id, plan):
    """Only include comparable salaries for this employer, never the company-wide roster."""
    from .models import Employee
    incoming = {r["document"] for r in plan["rows"]}
    omitted = {}
    for record, name, document in db.execute(select(CalculationRecord, Employee.full_name, Employee.document_number)
            .join(Employee, Employee.id == CalculationRecord.employee_id)
            .where(CalculationRecord.company_id == company_id, Employee.company_id == company_id,
                   CalculationRecord.reference_period == plan["period"], CalculationRecord.calculation_type == "suite_salary",
                   CalculationRecord.status.notin_(("Anulado", "Rectificado")),
                   CalculationRecord.result_json.contains('"rei_pdf_evidence"'))
            .order_by(CalculationRecord.id.desc())):
        doc = digits(document)
        if doc in incoming or doc in omitted:
            continue
        old = stored_declaration(record, plan)
        if old and old["document"] == doc:
            omitted[doc] = dict(name=name, document=doc, record_id=record.id, status=record.status,
                                salary_paid_ips=old["salary_paid_ips"], plan_id=old["plan_id"])
    return list(omitted.values())


def review_record(item, records, locks, linked, plan, previous, obsolete):
    """Return a draft only if both its identity and the operation are unambiguous."""
    if len(records) != 1:
        item["issues"].extend(locks)
        if records:
            item["issues"].append("Hay varias liquidaciones vigentes. Revisá los vínculos y las versiones.")
        return None
    record = records[0]
    comparison = existing_comparison(record, plan, item)
    item["existing_comparison"] = comparison
    documents = sorted(locks + linked[record.id])
    comparison["documents"] = documents
    comparison["can_open"] = record.source == "Centro laboral" and record.calculation_type == "suite_salary"
    if comparison["state"] == "unverified":
        item["issues"].append("La liquidación no tiene un respaldo REI comparable. Verificá el origen.")
        return None
    if comparison["state"] == "same":
        if object_json(record.result_json).get("rei_pdf_review_pending"):
            item["review_notes"].append("La declaración coincide, pero el borrador conserva una revisión pendiente.")
        return None
    if documents:
        item["issues"].append("Revisá los documentos vinculados antes de corregir este salario.")
    elif reason := replacement_issue(record):
        item["issues"].append(reason)
    elif record.employee_id in obsolete:
        item["issues"].append("Esta planilla ya fue sustituida. Verificá el orden de los PDF.")
    elif previous is not None and (item["document"] not in previous or
            differences(stored_declaration(record, plan), previous[item["document"]])):
        item["issues"].append("El PDF anterior no coincide con el borrador vigente. Verificá la versión.")
    else:
        return record
    return None
