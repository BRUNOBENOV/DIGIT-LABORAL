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
    return bool(re.search(r"(?m)^\s*" + re.escape(reference) + r"\s*$", header))


def recover_reop_qr(content, model):
    """Read only a matching individual receipt. No network, no token synthesis.

    A matching uploaded PDF is documentary evidence, not online authentication.
    Ambiguous, missing, malformed or unmatched evidence leaves the receipt unchanged.
    """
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
            for page in doc:
                if page.rect.width <= 0 or page.rect.height <= 0:
                    return None
                scale = min(2.5, 1800 / max(page.rect.width, page.rect.height))
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale),
                                      colorspace=fitz.csRGB, alpha=False)
                image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                # REOP originals may print white modules over a dark blue
                # background. Explicitly try both polarities and deduplicate.
                codes = set()
                for candidate in (image, ImageOps.invert(image)):
                    codes.update(barcode.text for barcode in zxingcpp.read_barcodes(
                        candidate, formats=zxingcpp.BarcodeFormat.QRCode)
                                 if valid_reop_qr_url(barcode.text))
                # All pages must describe the same receipt, with a single QR
                # whose reference matches the number printed by REOP.
                text = page.get_text()
                if len(codes) != 1 or not _matches_receipt(text, model):
                    return None
                if not _matches_official_reference(text, next(iter(codes))):
                    return None
                urls.update(codes)
                matched = True
        return next(iter(urls)) if matched and len(urls) == 1 else None
    except Exception:
        return None
