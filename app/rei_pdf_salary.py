"""Read the official text PDF Detalle de Planilla without inventing attendance."""
import re
import unicodedata
from hashlib import sha256

MAX_BYTES = 5_000_000
MONTHS = dict(zip("ENERO FEBRERO MARZO ABRIL MAYO JUNIO JULIO AGOSTO SEPTIEMBRE OCTUBRE NOVIEMBRE DICIEMBRE".split(), range(1, 13)))
AMOUNT = r"(?:\d{1,3}(?:\.\d{3})+|\d+)"
ROW = re.compile(r"^\s*(\d+)\s+(\d{4,15})\s+(.+?)\s+("+AMOUNT+r")\s+(\d{1,2})\s+("+AMOUNT+r")\s+([A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑ /_-]{0,39})\s*$")

def _fold(value):
    return "".join(c for c in unicodedata.normalize("NFKD", value.upper()) if not unicodedata.combining(c))

def parse_rei_text(text):
    from .portal_reconciliation import SnapshotError, validate_snapshot
    folded = _fold(text)
    if not all(k in folded for k in ("INSTITUTO DE PREVISION SOCIAL", "DECLARACION JURADA DE SALARIOS", "DETALLE DE PLANILLA")):
        raise SnapshotError("El PDF no corresponde al Detalle de Planilla REI.")
    def single(pattern, label):
        values = set(re.findall(pattern, folded, re.M))
        if len(values) != 1:
            raise SnapshotError("No se pudo identificar un único " + label + " de la planilla.")
        return values.pop()
    patronal = single(r"NRO\s+PATRONAL\s*:\s*([\d-]+)", "número patronal")
    ruc = single(r"\bRUC\s*:\s*([\d-]+)", "RUC")
    month, year = single(r"PERIODO\s*:\s*\d+\s*-\s*([A-Z]+)/(\d{4})", "período")
    if month not in MONTHS:
        raise SnapshotError("Mes REI no reconocido.")
    period = f"{year}-{MONTHS[month]:02d}"
    count = int(single(r"CAN\.?\s*ASEGUR\s*:\s*(\d+)", "cantidad de asegurados"))
    total = int(single(r"\bIMPONIBLE\s*:\s*("+AMOUNT+r")", "total imponible").replace(".", ""))
    plan_id = single(r"\bIDE\s*:\s*(\d+)", "identificador de planilla")
    rows = []
    for line in text.splitlines():
        match = ROW.fullmatch(line.upper())
        if not match:
            continue
        code, doc, name, real, days, taxable, movement = match.groups()
        rows.append(dict(document=doc, name=name.strip(), days_ips=int(days),
                         salary_real_ips=int(real.replace(".", "")), salary_paid_ips=int(taxable.replace(".", "")),
                         movement=movement.strip()))
    snapshot = dict(source="IPS_REI", patronal=patronal, period=period, rows=rows)
    validate_snapshot(snapshot, patronal, period)
    if len(rows) != count or sum(r["salary_paid_ips"] for r in rows) != total:
        raise SnapshotError("Las filas no coinciden con la cantidad o el total imponible oficial. No se importó ningún dato.")
    return dict(snapshot, ruc=ruc, plan_id=plan_id, total=total)

def parse_rei_pdf(raw):
    import fitz
    from .portal_reconciliation import SnapshotError
    if not raw.startswith(b"%PDF-") or len(raw) > MAX_BYTES:
        raise SnapshotError("Seleccioná un PDF REI de hasta 5 MB.")
    try:
        with fitz.open(stream=raw, filetype="pdf") as doc:
            if doc.needs_pass or not 1 <= len(doc) <= 50:
                raise SnapshotError("PDF protegido o con demasiadas páginas.")
            text = "\n".join(page.get_text(sort=True) for page in doc)
    except (RuntimeError, ValueError) as exc:
        raise SnapshotError("No se pudo leer el texto de la planilla PDF.") from exc
    return dict(parse_rei_text(text), sha256=sha256(raw).hexdigest())
