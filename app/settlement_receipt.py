"""Final receipt evidence. Never infer a QR from a number or change payroll amounts."""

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
        and not re.search(r"\b(?:ANULAD[OA]|RECTIFICAD[OA]|CANCELAD[OA])\b", text)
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
            ~Document.stored_name.startswith("reop/final/"),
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
    url = _receipt_qr(content, result)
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
    return document, url, content


def verified_consultation_url(document, result, content=None):
    """A changed, incomplete or conflicting attachment never supplies a QR."""
    state = result.get("document_state", {}).get("state")
    if not document or state in {"Anulado", "Anulada", "Rectificado", "Rectificada"} or result.get("partial"):
        return None
    evidence = result.get("settlement_reop_provenance") or {}
    content = _read(document) if content is None else content
    if not content or sha256(content).hexdigest() != evidence.get("sha256"):
        return None
    url = _receipt_qr(content, result)
    if url and parse_qs(urlsplit(url).query)["q"] == [result["identity"].get("reference")]:
        return url
    return None


def _rows(page):
    """Group the actual printed lines. The REOP PDF stores values before their labels."""
    groups = []
    for word in sorted(page.get_text("words"), key=lambda w: w[1] + w[3]):
        y = (word[1] + word[3]) / 2
        if not groups or y - groups[-1][0][0] > 5:
            groups.append([])
        groups[-1].append((y, word[0], word[4]))
    return [_norm(" ".join(w[2] for w in sorted(group, key=lambda w: w[1]))) for group in groups]


def _page_matches(page, model):
    from collections import Counter
    from .settlement_receipt_pdf import LABELS

    rows = _rows(page)
    if not rows or ("ORIGINAL" if page.number == 0 else "COPIA") not in rows:
        return False
    if page.get_links() or page.first_annot or "CONCEPTO INGRESO EGRESO" not in rows:
        return False
    header = rows.index("CONCEPTO INGRESO EGRESO")
    totals = next((i for i, r in enumerate(rows) if r.startswith("TOTAL INGRESO ")), -1)
    if totals <= header or len(rows) < totals + 3:
        return False

    # Require the amount on the correct row, with no extra or missing concept.
    def money(n):
        return f"{n:,}".replace(",", ".")

    concepts = Counter(
        f"{_norm(LABELS.get(row['label'], row['label']))} {money(row['amount'])}"
        for group in ("earnings", "deductions")
        for row in model[group]
    )
    if Counter(rows[header + 1 : totals]) != concepts:
        return False
    if rows[totals : totals + 3] != [
        f"TOTAL INGRESO {money(model['gross'])}",
        f"TOTAL EGRESO {money(model['discounts'])}",
        f"TOTAL A COBRAR {money(model['net'])}",
    ]:
        return False
    days = next((str(r["value"]) for r in model.get("facts", []) if r["label"] == "Días remunerados"), "")
    method = (model.get("document_state") or {}).get("payment_method") or model["identity"].get("payment_method")
    line = rows[header - 1]
    if not _has_date(line, {"end": date.fromisoformat(model["period"])}, "end"):
        return False
    if (days and not line.endswith(" " + days)) or (method and _norm(method) not in line):
        return False
    ci = re.sub(r"\D", "", model["identity"]["ci"])
    return bool(ci and any(line.replace(".", "").endswith(" " + ci) for line in rows[:header]))


def _receipt_qr(content, result):
    if result.get("partial") or result.get("document_state", {}).get("state") in {
        "Anulado",
        "Anulada",
        "Rectificado",
        "Rectificada",
        "Cancelado",
        "Cancelada",
    }:
        return None
    return _recover_pdf_qr(content, result, _valid_url, _matches, check_page=_page_matches)


def _same_reference(url, result):
    expected = result["identity"].get("reference")
    return bool(url and (not expected or parse_qs(urlsplit(url).query)["q"] == [expected]))


def matched_receipt(db, item, result):
    """Respect a pinned original. Never substitute a different file when it changes."""
    if not item.employee_id or result.get("partial"):
        return None
    if "settlement_reop_provenance" in result:
        document = receipt_document(db, item, result)
        content = _read(document) if document else None
        url = verified_consultation_url(document, result, content)
        return (document, url, content) if url else None
    # Files added after saving have their own record id and digest. They do not
    # alter the financial snapshot, even when the calculation is approved.
    prefix = f"reop/final/{item.id}/"
    documents = list(
        db.scalars(
            select(Document)
            .where(
                Document.company_id == item.company_id,
                Document.employee_id == item.employee_id,
                Document.content_type == "application/pdf",
                Document.stored_name.startswith(prefix),
            )
            .limit(2)
        )
    )
    if documents:
        if len(documents) != 1:
            return None
        doc = documents[0]
        content = _read(doc)
        if not content or doc.stored_name != prefix + sha256(content).hexdigest() + ".pdf":
            return None
        url = _receipt_qr(content, result)
        return (doc, url, content) if _same_reference(url, result) else None
    return None


def _employer(db, item):
    from .official_salary_import import _patronal

    if not item.employee or item.employee.company_id != item.company_id:
        return ""
    return _patronal(db, item.company, item.employee, "REOP").replace(".", "").strip()


def status_for(db, item, result, found):
    from . import settlement_portal

    if not found:
        return "missing"
    return settlement_portal.check_portal(found[1], _employer(db, item), result["period"])


def attach_original(db, item, result, content, user):
    """Accept an explicit REOP import once. Keep both original pages byte for byte."""
    from . import main as core
    from fastapi import HTTPException
    from . import settlement_portal
    from .models import CalculationRecord
    from .final_settlement_snapshot import settlement_document

    if not item.employee_id or not item.employee or item.employee.company_id != item.company_id:
        raise HTTPException(409, "Falta el legajo del funcionario.")
    url = _receipt_qr(content, result)
    if not _same_reference(url, result):
        raise HTTPException(
            422, "No coincide el PDF de terminación. Revisá ambos ejemplares, QR, cédula, RUC, fecha, días e importes."
        )
    status = settlement_portal.check_portal(url, _employer(db, item), result["period"])
    if status == "conflict":
        raise HTTPException(409, "REOP no confirma esta referencia para la patronal y la fecha del egreso.")
    lock = db.scalar(
        select(CalculationRecord)
        .where(
            CalculationRecord.id == item.id,
            CalculationRecord.company_id == item.company_id,
            CalculationRecord.employee_id == item.employee_id,
            CalculationRecord.calculation_type == "suite_settlement",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not lock or settlement_document(db, lock) != result:
        raise HTTPException(409, "La liquidación cambió. Volvé a abrirla.")
    prefix = f"reop/final/{item.id}/"
    existing = matched_receipt(db, item, result)
    if existing and existing[2] == content:
        return existing[0]
    already_imported = db.scalar(
        select(Document.id)
        .where(
            Document.company_id == item.company_id,
            Document.employee_id == item.employee_id,
            Document.stored_name.startswith(prefix),
        )
        .limit(1)
    )
    if existing or "settlement_reop_provenance" in result or already_imported:
        raise HTTPException(409, "Ya hay un original vinculado. Revisá el expediente antes de reemplazarlo.")
    document = Document(
        company_id=item.company_id,
        employee_id=item.employee_id,
        category="Liquidación final REOP",
        title=f"Liquidación final REOP · {item.reference_period}",
        stored_name=prefix + sha256(content).hexdigest() + ".pdf",
        original_name=f"REOP-liquidacion-final-{item.id}.pdf",
        content_type="application/pdf",
        content_bytes=content,
        uploaded_by=user.email,
    )
    db.add(document)
    db.flush()
    core.write_audit(
        db,
        user,
        "vincular_original_reop",
        "liquidacion",
        str(item.id),
        f"Documento #{document.id} · dos ejemplares cotejados · consulta {status}",
    )
    db.commit()
    return document


def automatic_document(db, employee, result):
    """Look for a unique match only in this employee's unassigned REOP files."""
    from sqlalchemy import or_

    if not employee or result.get("partial"):
        return None
    candidates = list(
        db.scalars(
            select(Document.id)
            .where(
                Document.company_id == employee.company_id,
                Document.employee_id == employee.id,
                Document.content_type == "application/pdf",
                ~Document.stored_name.startswith("reop/final/"),
                or_(
                    *(
                        column.ilike(filter_)
                        for column in (Document.category, Document.title, Document.original_name)
                        for filter_ in ("%reop%", "%terminaci%", "%liquidaci%final%")
                    )
                ),
            )
            .limit(7)
        )
    )
    if len(candidates) > 6:
        return None
    matches = []
    for key in candidates:
        document = _pdf_for_employee(db, employee.company_id, employee.id, key)
        if document and _same_reference(_receipt_qr(_read(document), result), result):
            matches.append(key)
    return matches[0] if len(matches) == 1 else None
