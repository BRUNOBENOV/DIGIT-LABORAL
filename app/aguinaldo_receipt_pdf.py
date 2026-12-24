"""Employer-issued aguinaldo. Keep the reference sheet and offer cut-ready A4 batches."""
from __future__ import annotations

from datetime import UTC
from zoneinfo import ZoneInfo
from io import BytesIO
from reportlab.lib.pagesizes import A4
from .receipt_brand import receipt_logo
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

# The uploaded model has a custom sheet height. Keeping its exact geometry
# is more faithful than resizing both vouchers to standard A4.
PAGE_SIZE = (595, 678)
WIDTH, HEIGHT = PAGE_SIZE
COPY_OFFSET = 319
NAVY = colors.Color(0.14118, 0.28235, 0.43137)
RED = colors.Color(0.55686, 0.09020, 0.06275)
PALE = colors.Color(0.93333, 0.93333, 0.93333)
WHITE = colors.white
BLACK = colors.black


def _draw_rect(pdf, x, top, width, height, *, fill=WHITE, border=False):
    pdf.setFillColor(fill)
    if border:
        pdf.setStrokeColor(NAVY)
        pdf.setLineWidth(0.45)
    pdf.rect(x, HEIGHT - top - height, width, height, stroke=int(border), fill=1)


def _text(pdf, value, x, top, max_width, *, font="Helvetica", size=6,
          color=BLACK, align="left", min_size=4.4):
    """Fit UTF-8 names and identifiers within source-model column widths."""
    value = str(value if value is not None else "").replace("\r", " ").replace("\n", " ").strip()
    actual_size = size
    while value and actual_size > min_size and pdfmetrics.stringWidth(value, font, actual_size) > max_width:
        actual_size -= 0.2
    if pdfmetrics.stringWidth(value, font, actual_size) > max_width:
        while value and pdfmetrics.stringWidth(value + "...", font, actual_size) > max_width:
            value = value[:-1]
        value += "..."
    pdf.setFillColor(color)
    pdf.setFont(font, actual_size)
    baseline = HEIGHT - top - actual_size
    if align == "center":
        pdf.drawCentredString(x + max_width / 2, baseline, value)
    elif align == "right":
        pdf.drawRightString(x + max_width, baseline, value)
    else:
        pdf.drawString(x, baseline, value)


def _heading(pdf, name, x, top, width, height=12):
    _draw_rect(pdf, x, top, width, height, fill=NAVY, border=True)
    _text(pdf, name, x + 4, top + 1, width - 8, font="Helvetica-Bold",
          size=7.2, color=WHITE, align="center")


def _value(pdf, value, x, top, width, height=12, *, bold=False, right=False):
    _draw_rect(pdf, x, top, width, height, border=True)
    _text(pdf, value, x + 4, top + 1.5, width - 8, align="right" if right else "left",
          font="Helvetica-Bold" if bold else "Helvetica", size=8.4)


def _issue_datetime(value):
    if value is None:
        return "Sin fecha de emisión registrada"
    instant=value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return instant.astimezone(ZoneInfo("America/Asuncion")).strftime("%d/%m/%Y %H:%M")


def _money(value):
    return f"{int(value or 0):,}".replace(",", ".")


def _copy(pdf, model, offset: int, name: str, logo):
    """Geometry transcribed from the supplied model, without REOP QR."""
    # Header: the red strip, navy title and light grey background stay in
    # exactly the same positions as the source document.
    _draw_rect(pdf, 30, offset + 37, 550, 51, fill=PALE)
    _draw_rect(pdf, 410, offset + 34, 170, 59, fill=RED)
    _draw_rect(pdf, 400, offset + 40, 180, 40, fill=NAVY)
    if logo:
        pdf.drawImage(ImageReader(BytesIO(logo)), 40, HEIGHT-offset-88, width=129.04, height=51, mask="auto")
    _text(pdf, model["employer_name"], 178, offset + 42, 214,
          font="Helvetica-Bold", size=11, color=NAVY, min_size=6)
    _text(pdf, "RUC " + str(model.get("employer_ruc") or "________________"), 178, offset + 58, 215, size=8.5)
    _text(pdf, model.get("company_city") or "Emisión del empleador", 178, offset + 71, 215, size=8)
    _text(pdf, "LIQUIDACIÓN DE AGUINALDO", 410, offset + 45, 166,
          size=11, color=WHITE)
    _text(pdf, f"N° {model['code']}", 410, offset + 67, 175, size=8,
          color=WHITE)
    _text(pdf, name, 415, offset + 81, 160, font="Helvetica-Bold",
          size=8, color=WHITE)

    for top, left_head, right_head, left_value, right_value in (
        (96, "EMPLEADOR", "RUC N°", model["employer_name"], model["employer_ruc"]),
        (120, "NOMBRE Y APELLIDO DEL TRABAJADOR", "C.I. N°",
         model["employee_name"], model["employee_ci"]),
    ):
        _heading(pdf, left_head, 30, offset + top, 420)
        _heading(pdf, right_head, 450, offset + top, 130)
        _value(pdf, left_value, 30, offset + top + 12, 420)
        _value(pdf, right_value, 450, offset + top + 12, 130)

    for x, width, label, value in (
        (30, 190, "CARGO", model.get("position") or "—"),
        (220, 170, "FORMA DE PAGO", model["payment_method"] or "NO REGISTRADA"),
        (390, 190, "FECHA Y HORA DE EMISIÓN", _issue_datetime(model.get("created_at"))),
    ):
        _heading(pdf, label, x, offset+144, width)
        _value(pdf, value, x, offset+156, width)

    _heading(pdf, "CONCEPTO", 30, offset+168, 350)
    _heading(pdf, "MONTO EN GS.", 380, offset+168, 200)
    _heading(pdf, "INGRESOS", 30, offset+180, 80)
    exercise = model["exercise"] or "NO INFORMADO"
    amount = _money(model["amount"])
    _value(pdf, f"Aguinaldo correspondiente al ejercicio {exercise}", 110, offset+180, 270)
    _value(pdf, amount, 380, offset+180, 200, right=True)
    _heading(pdf, "MONTO TOTAL DE INGRESO", 30, offset+192, 350)
    _value(pdf, amount, 380, offset+192, 200, bold=True, right=True)

    documented = model.get("payment_date") and model.get("payment_method")
    approved = model.get("status") in {"Aprobado", "Pagado"}
    if model.get("annulled"):
        legend = "ANULADO · Copia histórica. No acredita pago."
    elif not approved or not documented or model["amount"] <= 0:
        legend = ("Borrador" if not approved else "Pago pendiente de verificar") + " · No acredita pago."
    else:
        legend = f"Recibí Gs. {amount} en concepto de aguinaldo del ejercicio {exercise}."
    _text(pdf, legend, 30, offset+212, 420, size=9, font="Helvetica-Bold",
          color=NAVY if approved and documented and not model.get("annulled") else RED)
    # The original QR area remains empty. Only signed copies evidence receipt.
    for x, width, title in ((30, 204, "FIRMA DEL EMPLEADOR"), (250, 200, "FIRMA DEL EMPLEADO")):
        _draw_rect(pdf, x, offset+230, width, 45, border=True)
        _heading(pdf, title, x, offset+275, width, height=15)
    if documented:
        _text(pdf, "Fecha efectiva de pago: "+model["payment_date"].strftime("%d/%m/%Y"),
              291, offset+298, 289, size=8.5)
    _text(pdf, "Original: Empleador" if name == "ORIGINAL" else "Duplicado: Trabajador",
          30, offset+298, 234, font="Helvetica-Bold", size=8)
    _text(pdf, "DIGIT-LABORAL", 30, offset+311, 158, size=6.5, color=NAVY)


def build_aguinaldo_receipts(models, *, logo=None, a4=True):
    """One sheet per worker, both copies from the same record and header."""
    stream = BytesIO()
    size = A4 if a4 else PAGE_SIZE
    pdf = canvas.Canvas(stream, pagesize=size, pageCompression=1, invariant=1)
    pdf.setTitle("Liquidación de aguinaldo | Digit Laboral")
    pdf.setAuthor("DIGIT-LABORAL")
    for model in models:
        artwork = logo or receipt_logo(model["employer_name"])
        for i, name in enumerate(("ORIGINAL", "DUPLICADO · COPIA")):
            pdf.saveState()
            if a4:
                pdf.translate(0, A4[1]-HEIGHT-(A4[1]/2-350)/2-i*A4[1]/2)
            _copy(pdf, model, 0 if a4 else i*COPY_OFFSET, name, artwork)
            pdf.restoreState()
        pdf.setDash(3, 4)
        pdf.setStrokeColor(colors.HexColor("#9FAEBC"))
        pdf.setLineWidth(.5)
        pdf.line(30, size[1]/2, 580, size[1]/2)
        pdf.showPage()
    pdf.save()
    return stream.getvalue()


def build_aguinaldo_receipt_pdf(model, *, logo=None, a4=False):
    return build_aguinaldo_receipts([model], logo=logo, a4=a4)
