"""Cotejo de solo lectura con el consultor público de liquidaciones del MTESS."""

from __future__ import annotations

import http.client
import re
from functools import lru_cache
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from .reop_receipt_qr import _norm

HOST = "regobpat.mtess.gov.py"
PATH = "/qr_consultor/qr_global/liquidaciones.php"
LIMIT = 96 * 1024


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.body = []

    def handle_starttag(self, tag, attrs):
        if tag in ("head", "script", "style", "template", "noscript"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ("head", "script", "style", "template", "noscript"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip:
            self.body.append(data)


def compare_portal(html, reference, patronal, period):
    """The public response identifies a receipt, employer and date, never the employee or totals."""
    parser = _VisibleText()
    parser.feed(html)
    parser.close()
    text = " ".join(" ".join(parser.body).split())
    norm = _norm(text)
    if re.search(r"\b(?:INVALID[OA]S?|ANULAD[OA]S?|REVOCAD[OA]S?|NO VALID[OA]S?|NO REGISTRAD[OA]S?)\b", norm):
        return "conflict"
    if not re.search(r"\bDATOS VALIDOS\b", norm):
        return "unavailable"
    ids = re.findall(r"Nro\.?\s*Liquidaci[oó]n\s+Terminaci[oó]n\s*:\s*([A-Za-z0-9_-]+)(?=\s|$)", text, re.I)
    employers = re.findall(r"NUMERO PATRONAL\s*:\s*([0-9.]+)(?=\s|$)", norm)
    dates = re.findall(r"PERIODO ANO\s*:\s*(\d{4}-\d\d-\d\d)(?=\s|$)", norm)
    if not ids or not employers or not dates:
        return "unavailable"
    if ids != [reference] or [s.replace(".", "") for s in employers] != [patronal] or dates != [period]:
        return "conflict"
    return "verified"


def _download(reference):
    # Query only the observed final destination for module 24. No arbitrary
    # URLs, cookies, automatic redirects or logging of receipt references.
    conn = http.client.HTTPSConnection(HOST, timeout=4)
    try:
        conn.request("GET", f"{PATH}?q={reference}&m=24", headers={"Accept": "text/html", "Connection": "close"})
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "text/html":
            return ""
        raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            return ""
        return raw.decode(response.headers.get_content_charset() or "utf-8")
    finally:
        conn.close()


@lru_cache(maxsize=128)
def _status(reference, patronal, period, window):
    try:
        return compare_portal(_download(reference), reference, patronal, period)
    except (http.client.HTTPException, OSError, ValueError, LookupError):
        return "unavailable"


def check_portal(qr_url, patronal, period):
    """Called only with URLs from matching REOP documents, never an input field."""
    from .settlement_receipt import _valid_url

    if not _valid_url(qr_url):
        return "missing"
    if not re.fullmatch(r"[0-9]{1,20}", patronal or ""):
        return "no_employer"
    reference = parse_qs(urlsplit(qr_url).query)["q"][0]
    return _status(reference, patronal, period, int(monotonic() // 60))
