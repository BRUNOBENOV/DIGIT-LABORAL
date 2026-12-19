"""Recover a consultation URL from a linked REOP salary receipt, never mint a token."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import parse_qs, urlsplit

import fitz
from PIL import Image, ImageOps


def valid_reop_qr_url(value):
    if not isinstance(value, str) or len(value) > 512 or any(c.isspace() for c in value):
        return False
    try:
        url = urlsplit(value)
        query = parse_qs(url.query, strict_parsing=True)
        return (url.scheme == "https" and url.netloc == "regobpat.mtess.gov.py"
                and url.path == "/qr_consultor/qr_global/index.php" and not url.fragment
                and set(query) == {"m", "q"} and query["m"] == ["19"]
                and len(query["q"]) == 1 and 16 <= len(query["q"][0]) <= 450)
    except (ValueError, TypeError):
        return False


def _norm(value):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", str(value or ""))
                            if not unicodedata.combining(c)).upper().split())


def _has_number(text, value):
    # Exact numeric boundaries, accepting dots used as Guaraní thousands separators.
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return False
    pattern = r"(?<!\d)" + r"[. ]?".join(digits) + r"(?!\d)"
    return bool(re.search(pattern, text))


def _has_ruc(text, value):
    parts = str(value or "").split("-")
    if len(parts) != 2 or not all(part.strip().isdigit() for part in parts):
        return False
    base, dv = (part.strip() for part in parts)
    pattern = r"(?<!\d)" + r"[. ]?".join(base) + r"\s*-\s*" + re.escape(dv) + r"(?!\d)"
    return bool(re.search(pattern, text))


def _has_date(text, model, field):
    value = model.get(field)
    if not value:
        return False
    months = ("ENERO","FEBRERO","MARZO","ABRIL","MAYO","JUNIO","JULIO","AGOSTO",
              "SETIEMBRE","OCTUBRE","NOVIEMBRE","DICIEMBRE")
    if not hasattr(value, "strftime"):
        return False
    month = months[value.month - 1]
    candidates = (value.strftime("%d/%m/%Y"), f"{value.day}/{value.month}/{value.year}",
                  value.isoformat(), f"{value.day:02d} DE {month} DE {value.year}",
                  f"{value.day} DE {month} DE {value.year}")
    if value.month == 9:
        candidates += tuple(x.replace("SETIEMBRE", "SEPTIEMBRE") for x in candidates)
    return any(re.search(r"(?<!\d)" + re.escape(x) + r"(?!\d)", text) for x in candidates)


def _matches_receipt(text, model):
    text = _norm(text)
    if "MINISTERIO DE TRABAJO" not in text or "LIQUIDACION DE SALARIO" not in text:
        return False
    if any(x in text for x in ("DIGIT-LABORAL", "ANULADO", "CONSTANCIA DE LIQUIDACION")):
        return False
    if not (_has_ruc(text, model.get("employer_ruc"))
            and _has_number(text, model.get("employee_ci"))
            and _has_date(text, model, "period_start")
            and _has_date(text, model, "period_end")):
        return False
    return all(model.get(key) is not None and
               (model[key] == 0 or _has_number(text, model[key]))
               for key in ("gross", "discounts", "net"))


def _matches_official_reference(text, url):
    """The q parameter must equal the official receipt number printed in its header."""
    reference = parse_qs(urlsplit(url).query)["q"][0]
    # Use case-sensitive text: official IDs are opaque, not case-folded.
    header = re.split(r"(?im)^\s*EMPLEADOR\s*$", text, maxsplit=1)[0]
    return bool(re.search(r"(?m)^\s*(?:N[°ºo]\.?\s*:?\s*)?" + re.escape(reference) + r"\s*$", header))


def recover_reop_qr(content, model):
    """Read only a matching individual receipt. No network, no token synthesis.

    A matching uploaded PDF is documentary evidence, not online authentication.
    Ambiguous, missing, malformed or unmatched evidence leaves the receipt unchanged.
    """
    return _recover_pdf_qr(content, model, valid_reop_qr_url, _matches_receipt)


def _recover_pdf_qr(content, model, valid_url, matches_receipt, *, check_page=None):
    if model.get("is_annulled") or not content or len(content) > 8 * 1024 * 1024:
        return None
    if not content.startswith(b"%PDF"):
        return None
    try:
        import zxingcpp
        urls = set()
        matched = False
        with fitz.open(stream=content, filetype="pdf") as doc:
            if doc.is_encrypted or not 1 <= len(doc) <= 4:
                return None
            if check_page and (len(doc) != 2 or doc.embfile_count() or doc.is_form_pdf):
                return None
            for page in doc:
                if page.rect.width <= 0 or page.rect.height <= 0:
                    return None
                if check_page and not check_page(page, model):
                    return None
                scale = min(2.5, 1800 / max(page.rect.width, page.rect.height))
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale),
                                      colorspace=fitz.csRGB, alpha=False)
                image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                # REOP originals may print white modules over a dark blue
                # background. Explicitly try both polarities and deduplicate.
                codes = set()
                for candidate in (image, ImageOps.invert(image)):
                    detected = zxingcpp.read_barcodes(candidate, formats=zxingcpp.BarcodeFormat.QRCode)
                    if check_page and (len(detected) > 1 or any(not valid_url(code.text) for code in detected)):
                        return None
                    codes.update(code.text for code in detected if valid_url(code.text))
                # All pages must describe the same receipt, with a single QR
                # whose reference matches the number printed by REOP.
                text = page.get_text()
                if len(codes) != 1 or not matches_receipt(text, model):
                    return None
                if not _matches_official_reference(text, next(iter(codes))):
                    return None
                urls.update(codes)
                matched = True
        return next(iter(urls)) if matched and len(urls) == 1 else None
    except Exception:
        return None


def recover_portal_evidence(evidence, model, listed_reference=""):
    """Accept only actual readable receipt evidence returned by the assistant."""
    import base64
    if not isinstance(evidence, dict) or model.get("is_annulled"):
        return None
    url = evidence.get("url", "")
    if evidence.get("pdf"):
        raw = evidence["pdf"]
        if not isinstance(raw, str) or len(raw) > 1_000_000:
            return None
        try:
            recovered = recover_reop_qr(base64.b64decode(raw, validate=True), model)
        except (ValueError, TypeError):
            return None
        if not recovered or (url and url != recovered):
            return None
        url = recovered
    else:
        text = evidence.get("text")
        if (not isinstance(text, str) or not 0 < len(text) <= 16000
                or not valid_reop_qr_url(url)
                or not _matches_receipt(text, model)
                or not _matches_official_reference(text, url)):
            return None
    if not valid_reop_qr_url(url):
        return None
    token = parse_qs(urlsplit(url).query)["q"][0]
    if re.fullmatch(r"[A-Za-z0-9]{20}", listed_reference or "") and token != listed_reference:
        return None
    return url


def receipt_signature(item, model):
    from hashlib import sha256
    import json
    from .salary_data import calculation_fingerprint
    data = [item.id, calculation_fingerprint(item), item.amount,
            *[model.get(k) for k in ("employer_ruc","employee_ci","period_start",
                                    "period_end","gross","discounts","net")]]
    return sha256(json.dumps(data, default=str, separators=(",",":")).encode()).hexdigest()


def bind_portal_receipts(db, company, period, patronal, snapshot, evidence):
    """Store links by immutable calculation identity, not worker name or gross alone."""
    from sqlalchemy import select
    from .models import Employee
    from .official_salary_import import _patronal
    from .reop_ledger import doc_key
    from .salary_data import salary_query, select_salary_versions, APPROVED
    from .salary_report_service import build_salary_report_model
    rows = list(db.scalars(salary_query(company.id, period)))
    selected = select_salary_versions(rows)
    workers = {e.id:e for e in db.scalars(select(Employee).where(Employee.company_id==company.id))}
    bindings = dict(snapshot.get("receipt_qrs") or {})
    accepted = 0
    for entry in evidence:
        if not isinstance(entry,dict) or not isinstance(entry.get("number"),str):
            continue
        listed = [r for r in snapshot["records"] if r["number"]==entry["number"]]
        if len(listed)!=1:
            continue
        row=listed[0]
        if row["status"].casefold() not in {"confirmado","confirmada"}:
            continue
        if sum(r["document"]==row["document"] for r in snapshot["records"])!=1:
            continue
        matches = [(item,workers[eid]) for eid,item in selected.items()
                   if eid in workers and item.status in APPROVED and workers[eid].ips_contributor
                   and doc_key(workers[eid].document_number)==row["document"]
                   and _patronal(db,company,workers[eid],"REOP").replace(".","")==patronal]
        if len(matches)!=1:
            continue
        item,worker=matches[0]
        # Multiple approved local versions cannot be assigned by identical amounts.
        if sum(r.employee_id==worker.id and r.status in APPROVED for r in rows)!=1:
            continue
        model=build_salary_report_model(db,item,company,worker)
        if model["gross"]!=row["income"] or model["net"]!=item.amount:
            continue
        url=recover_portal_evidence(entry.get("evidence"),model,row.get("receipt",""))
        if not url:
            continue
        if any(v.get("url")==url and k!=str(item.id) for k,v in bindings.items()):
            continue
        bindings[str(item.id)]={"url":url,"number":row["number"],
                                "signature":receipt_signature(item,model)}
        accepted+=1
    return bindings,accepted


def attach_reop_qr(db, company, item, model, storage):
    """Same lookup for preview, individual PDF and monthly ZIP; never use a stale mapping."""
    from sqlalchemy import select
    from .models import IntegrationBatch, Employee
    from .reop_month import read_month
    from .reop_ledger import doc_key
    from .official_salary_import import _patronal
    from .salary_data import APPROVED, salary_query, select_salary_versions
    if item.status not in APPROVED or model.get("is_annulled"):
        return
    records=list(db.scalars(salary_query(company.id,item.reference_period,item.employee_id)))
    current=select_salary_versions(records).get(item.employee_id)
    if not current or current.id!=item.id or sum(r.status in APPROVED for r in records)!=1:
        return
    employee=db.get(Employee,item.employee_id)
    if not employee or employee.company_id!=company.id or not employee.ips_contributor:
        return
    patronal=_patronal(db,company,employee,"REOP").replace(".","")
    month=read_month(db,company.id,item.reference_period)
    snapshot=(month.snapshots or {}).get(patronal) if month else None
    if snapshot is not None:
        matches=[r for r in snapshot.get("records",[]) if r["document"]==doc_key(employee.document_number)]
        if (len(matches)!=1 or matches[0]["status"].casefold() not in {"confirmado","confirmada"}
                or matches[0]["income"]!=model.get("gross")):
            return
        binding=(snapshot.get("receipt_qrs") or {}).get(str(item.id),{})
        url=binding.get("url")
        if (binding.get("number")==matches[0]["number"] and
                binding.get("signature")==receipt_signature(item,model) and valid_reop_qr_url(url)):
            model["reop_consultation_url"]=url
        # Once a listing has been reviewed, do not fall back to an older receipt
        # if its current reference could not be recovered.
        return
    candidates=list(db.scalars(select(IntegrationBatch).where(
        IntegrationBatch.company_id==company.id, IntegrationBatch.calculation_record_id==item.id,
        IntegrationBatch.authority=="REOP",IntegrationBatch.batch_type=="Liquidación salarial individual",
        IntegrationBatch.period==item.reference_period,IntegrationBatch.status=="Aceptado"
    ).order_by(IntegrationBatch.id.desc()).limit(2)))
    if len(candidates)==1:
        batch=candidates[0]
        try:
            pdf=bytes(batch.receipt_bytes) if batch.receipt_bytes is not None else (
                storage.get(batch.receipt_storage_key) if batch.receipt_storage_key else None)
            model["reop_consultation_url"]=recover_reop_qr(pdf,model)
        except Exception:
            pass
