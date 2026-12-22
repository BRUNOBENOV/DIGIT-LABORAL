"""Recibo de liquidación final. El desglose técnico se exporta por separado."""

from __future__ import annotations

from datetime import date
from io import BytesIO

import qrcode
from reportlab.lib.colors import HexColor, white
from reportlab.lib.textsplit import wordSplit
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from .aguinaldo_receipt_pdf import NAVY, RED, PALE, _issue_datetime, _money
from .receipt_brand import receipt_logo

PAGE = (595, 1000)
INK = HexColor("#101B29")
MUTED = HexColor("#465969")
LINE = HexColor("#25384B")
LIGHT = HexColor("#F0F4F8")
LABELS = {
    "Salario del período": "SALARIO BÁSICO",
    "Indemnización ordinaria por antigüedad": "INDEMNIZACIÓN",
    "Indemnización por preaviso no cumplido": "PREAVISO NO CUMPLIDO",
    "Vacaciones pendientes": "VACACIONES CAUSADAS",
    "Vacaciones pendientes con pago doble": "VACACIONES CAUSADAS · PAGO DOBLE",
    "Aguinaldo devengado": "AGUINALDO PROPORCIONAL",
    "Aporte IPS del trabajador": "APORTE SEGURIDAD SOCIAL",
}
MONTHS = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)


def _date(value):
    try:
        d = date.fromisoformat(value)
        return f"{d.day:02d} de {MONTHS[d.month - 1]} de {d.year}"
    except (TypeError, ValueError):
        return value or "—"


def _rect(pdf, x, y, w, h, fill, border=True):
    pdf.setStrokeColor(LINE)
    pdf.setLineWidth(0.65)
    pdf.setFillColor(fill)
    pdf.rect(x, PAGE[1] - y - h, w, h, stroke=int(border), fill=1)


def _text(pdf, x, y, w, h, value, *, size=10, bold=False, color=INK, align="left"):
    text = " ".join(str(value).split())
    font = "Helvetica-Bold" if bold else "Helvetica"
    while size > 6.6 and stringWidth(text, font, size) > w - 12:
        size -= 0.2
    lines = simpleSplit(text, font, size, w - 12)
    if any(stringWidth(line, font, size) > w - 12 for line in lines):
        lines = [line for _, line in wordSplit(text, [w - 12], font, size)]
    if len(lines) > 1 and len(lines) * (size + 1) > h:
        raise ValueError("El texto del recibo no cabe en el espacio disponible.")
    pdf.setFillColor(color)
    pdf.setFont(font, size)
    baseline = PAGE[1] - y - h / 2 - size * 0.34 + (len(lines) - 1) * (size + 1) / 2
    for line in lines:
        if align == "center":
            pdf.drawCentredString(x + w / 2, baseline, line)
        elif align == "right":
            pdf.drawRightString(x + w - 7, baseline, line)
        else:
            pdf.drawString(x + 6, baseline, line)
        baseline -= size + 1


def _head(pdf, x, y, w, value):
    _rect(pdf, x, y, w, 20, NAVY)
    _text(pdf, x, y, w, 20, value, bold=True, color=white, size=9.4, align="center")


def _rows(model):
    for is_income, key in ((True, "earnings"), (False, "deductions")):
        for row in model[key]:
            label = row.get("label") or "Concepto"
            yield LABELS.get(label, label.upper()), _money(row["amount"]), is_income


def _sheet(pdf, model, copy, rows, index, pages, created_at, qr_url, logo):
    identity = model["identity"]
    details = model.get("document_state") or {}
    state = details.get("state") or "Borrador"
    invalid = state in {"Anulado", "Anulada", "Rectificado", "Rectificada"}
    partial = model.get("partial")
    status = "SUBTOTAL PARCIAL" if partial and not invalid else state.upper()
    code = f"DL-LF-{details['calculation_id']:06d}" if details.get("calculation_id") else "SIN GUARDAR"
    facts = {r["label"]: r["value"] for r in model.get("facts", [])}
    # The source uses a 595 x 1000 pt page with a 550 pt grid and a red tab.
    _rect(pdf, 28, 50, 550, 60, PALE, False)
    if logo:
        pdf.drawImage(ImageReader(BytesIO(logo)), 32, PAGE[1] - 105, width=122, height=48, preserveAspectRatio=True)
    _text(pdf, 156, 56, 219, 17, identity.get("employer") or "Empleador", bold=True, size=11, color=NAVY)
    _text(pdf, 156, 73, 219, 14, "Emisión del empleador · DIGIT-LABORAL", size=9)
    _text(pdf, 156, 89, 219, 14, _issue_datetime(created_at) if created_at else model.get("issued_date", ""), size=9)
    _rect(pdf, 388, 40, 190, 80, RED, False)
    _rect(pdf, 378, 52, 200, 50, NAVY, False)
    _text(pdf, 381, 54, 195, 21, "LIQUIDACIÓN FINAL DE HABERES", size=10.5, bold=True, color=white)
    _text(pdf, 381, 77, 195, 19, f"N°  {code}", color=white)
    _text(pdf, 389, 102, 188, 18, f"{copy}  ·  {status}", size=8.5, bold=True, color=white)

    y = 122
    for fields in (
        [(420, "EMPLEADOR", identity.get("employer")), (130, "RUC N°", identity.get("ruc"))],
        [(420, "NOMBRE Y APELLIDO DEL TRABAJADOR", identity.get("employee")), (130, "C.I. N°", identity.get("ci"))],
        [
            (210, "FECHA DE EGRESO", _date(model.get("period"))),
            (210, "FORMA DE PAGO", details.get("payment_method") or identity.get("payment_method")),
            (130, "DÍAS REMUNERADOS", facts.get("Días remunerados")),
        ],
    ):
        x = 28
        for width, label, value in fields:
            _head(pdf, x, y, width, label)
            _rect(pdf, x, y + 20, width, 22, white)
            _text(pdf, x, y + 20, width, 22, value or "—", align="center" if len(fields) == 3 else "left")
            x += width
        y += 42

    for x, w, label in ((28, 280, "CONCEPTO"), (308, 130, "INGRESO"), (438, 140, "EGRESO")):
        _head(pdf, x, y, w, label)
    y += 20
    for label, value, income in rows:
        _rect(pdf, 28, y, 280, 22, white)
        _text(pdf, 28, y, 280, 22, label, size=9.4)
        _rect(pdf, 308, y, 130, 22, white)
        _rect(pdf, 438, y, 140, 22, white)
        _text(pdf, 308 if income else 438, y, 130 if income else 140, 22, value, align="right")
        y += 22
    if index < pages:
        _text(
            pdf, 28, y + 8, 550, 22, f"{copy} · Página {index} de {pages} · Continúa en la página siguiente", color=NAVY
        )
        return

    y += 5
    total = "SUBTOTAL PARCIAL" if partial else "TOTAL A COBRAR"
    for label, key in (("TOTAL INGRESO", "gross"), ("TOTAL EGRESO", "discounts"), (total, "net")):
        final = key == "net"
        _rect(pdf, 28, y, 280, 23, NAVY)
        _text(pdf, 28, y, 280, 23, label, bold=True, size=10, color=white)
        _rect(pdf, 308, y, 270, 23, LIGHT if final else white)
        _text(pdf, 308, y, 270, 23, _money(model[key]), align="right", size=12 if final else 10.5, bold=final)
        y += 23

    y += 10
    if invalid or partial:
        _text(pdf, 28, y, 550, 35, f"{status} · Solo para revisión. No habilitado para firma.", bold=True, color=RED)
        y += 44
    else:
        boxes = (
            ((28, 205, "FIRMA DEL EMPLEADOR"), (248, 201, "FIRMA DEL TRABAJADOR"))
            if qr_url
            else ((28, 267, "FIRMA DEL EMPLEADOR"), (311, 267, "FIRMA DEL TRABAJADOR"))
        )
        for x, w, label in boxes:
            _rect(pdf, x, y, w, 72, white)
            _head(pdf, x, y + 76, w, label)
        if qr_url:
            image = BytesIO()
            qrcode.make(qr_url, border=4, box_size=8).save(image, format="PNG")
            pdf.drawImage(ImageReader(image), 470, PAGE[1] - y - 90, 91, 91)
            pdf.linkURL(qr_url, (470, PAGE[1] - y - 90, 561, PAGE[1] - y + 1), relative=0, thickness=0)
            _text(pdf, 454, y + 87, 124, 13, "Consulta REOP", size=8.5, bold=True, align="center", color=NAVY)
        y += 108

    if details.get("payment_date"):
        _text(pdf, 22, y, 556, 16, "Pago registrado el " + details["payment_date"], size=9)
        y += 16
    if qr_url and not partial and not invalid:
        _text(
            pdf, 22, y, 556, 16, "Referencia del recibo REOP adjunto  ·  " + identity["reference"], color=MUTED, size=9
        )
        y += 16
    _text(
        pdf,
        22,
        y,
        556,
        16,
        "Importes en guaraníes. La emisión de este documento no acredita por sí sola el pago ni la firma.",
        size=9,
        color=MUTED,
    )
    owner = "Original para el empleador" if copy == "ORIGINAL" else "Copia para el trabajador"
    _text(pdf, 22, y + 20, 556, 16, owner, bold=True, size=9, color=NAVY)
    if pages > 1:
        _text(pdf, 380, y + 20, 198, 16, f"Página {index} de {pages}", size=9, align="right")


def build_settlement_receipt_pdf(model, *, created_at=None, qr_url=None, logo=None):
    """Both copies use the same integer amounts. No calculation or DB access."""
    if model.get("kind") != "settlement":
        raise ValueError("Se requiere una liquidación final.")
    stream = BytesIO()
    pdf = Canvas(stream, pagesize=PAGE, pageCompression=1, invariant=1)
    pdf.setTitle("Liquidación final de haberes | Digit Laboral")
    pdf.setAuthor("DIGIT-LABORAL")
    logo = logo or receipt_logo(model["identity"].get("employer"))
    rows = list(_rows(model))
    batches = [rows[i : i + 18] for i in range(0, len(rows), 18)] or [[]]
    for name in ("ORIGINAL", "COPIA"):
        for i, batch in enumerate(batches, 1):
            _sheet(pdf, model, name, batch, i, len(batches), created_at, qr_url, logo)
            pdf.showPage()
    pdf.save()
    return stream.getvalue()
