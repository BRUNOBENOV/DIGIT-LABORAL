"""Read-only final receipt projection. Never infer a REOP URL from a number."""

from __future__ import annotations

import re
from datetime import date
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from .labor_calculator import CalculationError
from .models import Document
from .reop_receipt_qr import _has_date, _has_number, _has_ruc, _norm, _recover_pdf_qr
from .settlement_evidence import document_id
from .storage_service import storage


def _valid_url(value):
    if not isinstance(value, str) or len(value) > 512 or any(c.isspace() for c in value):
        return False
    try:
        url = urlsplit(value)
        query = parse_qs(url.query, strict_parsing=True, keep_blank_values=True)
        return (
            url.scheme == "https"
            and url.netloc == "regobpat.mtess.gov.py"
            and url.path == "/qr_consultor/qr_global/index.php"
            and not url.fragment
            and set(query) == {"m", "t", "q"}
            and query["m"] == ["24"]
            and query["t"] == ["l"]
            and len(query["q"]) == 1
            and bool(re.fullmatch("[A-Za-z0-9_-]{16,128}", query["q"][0]))
        )
    except ValueError:
        return False


def _matches(text, model):
    text = _norm(text)
    amounts = [model[k] for k in ("gross", "discounts", "net")]
    amounts.extend(r["amount"] for k in ("earnings", "deductions") for r in model[k])
    return (
        "MINISTERIO DE TRABAJO" in text
        and "LIQUIDACION FINAL DE HABERES" in text
        and "ANULADO" not in text
        and "DIGIT-LABORAL" not in text
        and _has_ruc(text, model["identity"]["ruc"])
        and _has_number(text, model["identity"]["ci"])
        and _has_date(text, {"end": date.fromisoformat(model["period"])}, "end")
        and all(n == 0 or _has_number(text, n) for n in amounts)
    )


def _pdf_for_employee(db, company_id, employee_id, key):
    if not key or not employee_id:
        return None
    return db.scalar(
        select(Document).where(
            Document.id == key,
            Document.company_id == company_id,
            Document.employee_id == employee_id,
            Document.content_type == "application/pdf",
        )
    )


def receipt_document(db, item, result):
    """Only a document bound to this record and scoped to its employee."""
    evidence = result.get("settlement_reop_provenance")
    if not isinstance(evidence, dict) or not item.employee_id:
        return None
    key = document_id(evidence.get("document_id"))
    if not key or not re.fullmatch("[0-9a-f]{64}", str(evidence.get("sha256", ""))):
        return None
    return _pdf_for_employee(db, item.company_id, item.employee_id, key)


def _read(document):
    try:
        return (
            bytes(document.content_bytes) if document.content_bytes is not None else storage.get(document.stored_name)
        )
    except Exception:
        return None


def bind_receipt(db, employee, result, selected_id):
    """Check the optional original once on save, never on live keystrokes."""
    document = _pdf_for_employee(db, employee.company_id, employee.id, document_id(selected_id))
    content = _read(document) if document is not None else None
    url = _recover_pdf_qr(content, result, _valid_url, _matches) if not result["partial"] else None
    if not url:
        raise CalculationError(
            "No se pudo vincular el PDF REOP. Verificá la liquidación completa, el RUC, la cédula, la fecha, "
            "los importes y el QR del original o guardá sin adjuntarlo.",
            "settlement_receipt_id",
        )
    reference = parse_qs(urlsplit(url).query)["q"][0]
    if result["identity"].get("reference") not in {"", reference}:
        raise CalculationError("La referencia no coincide con el número del recibo REOP.", "reference")
    result["identity"]["reference"] = reference
    result["settlement_reop_provenance"] = {"document_id": document.id, "sha256": sha256(content).hexdigest()}


def verified_consultation_url(document, result):
    """A changed, incomplete or conflicting attachment never supplies a QR."""
    state = result.get("document_state", {}).get("state")
    if not document or state in {"Anulado", "Anulada", "Rectificado", "Rectificada"} or result.get("partial"):
        return None
    evidence = result.get("settlement_reop_provenance") or {}
    content = _read(document)
    if not content or sha256(content).hexdigest() != evidence.get("sha256"):
        return None
    url = _recover_pdf_qr(content, result, _valid_url, _matches)
    if url and parse_qs(urlsplit(url).query)["q"] == [result["identity"].get("reference")]:
        return url
    return None
