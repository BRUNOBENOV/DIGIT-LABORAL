"""Aguinaldo receipt with the reference model's exact sheet geometry.

Keeps the 595 x 678 pt original/copy layout, 319-pt repeat, original colors, grid, spacing and signature areas. The issuer is DIGIT-LABORAL, with its own
logo and numbering. No official QR or ministry attribution is generated.
"""
from __future__ import annotations

from datetime import UTC
from zoneinfo import ZoneInfo
from PIL import Image
from functools import lru_cache
from io import BytesIO
from pathlib import Path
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
DIGIT_LOGO_PATH = Path(__file__).resolve().parent / "static" / "branding" / "digit-laboral-logo-267.webp"


def _draw_rect(pdf, x, top, width, height, *, fill=WHITE, border=False):
    pdf.setFillColor(fill)
    if border:
        pdf.setStrokeColor(BLACK)
        pdf.setLineWidth(0.7)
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
    else:
        pdf.drawString(x, baseline, value)


def _heading(pdf, name, x, top, width, height=10):
    _draw_rect(pdf, x, top, width, height, fill=NAVY, border=True)
    _text(pdf, name, x + 4, top + 1, width - 8, font="Helvetica-Bold",
          size=6, color=WHITE, align="center")


def _value(pdf, value, x, top, width, height=10, *, bold=False):
    _draw_rect(pdf, x, top, width, height, border=True)
    _text(pdf, value, x + 2, top + 1, width - 4,
          font="Helvetica-Bold" if bold else "Helvetica", size=6)


@lru_cache(maxsize=1)
def _digit_logo_bytes():
    """Fit the application's own logo into the established header slot."""
    with Image.open(DIGIT_LOGO_PATH) as source:
        artwork=source.convert("RGBA")
    artwork.thumbnail((516,204), Image.Resampling.LANCZOS)
    background=Image.new("RGBA",(516,204),(238,238,238,255))
    background.alpha_composite(artwork,((516-artwork.width)//2,(204-artwork.height)//2))
    output=BytesIO()
    background.convert("RGB").save(output,format="PNG")
    return output.getvalue()


def _logo(pdf, offset):
    pdf.drawImage(ImageReader(BytesIO(_digit_logo_bytes())),
        40, HEIGHT - offset - 88, width=129.04, height=51, mask="auto")


def _issue_datetime(value):
    if value is None:
        return "Sin fecha de emisión registrada"
    instant=value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return instant.astimezone(ZoneInfo("America/Asuncion")).strftime("%d/%m/%Y %H:%M")


def _money(value):
    return f"{int(value or 0):,}".replace(",", ".")


def _copy(pdf, model, offset: int, name: str):
    """Geometry transcribed from the supplied model, without REOP QR."""
    # Header: the red strip, navy title and light grey background stay in
    # exactly the same positions as the source document.
    _draw_rect(pdf, 30, offset + 42, 560, 45, fill=PALE)
    _draw_rect(pdf, 410, offset + 40, 180, 53, fill=RED)
    _draw_rect(pdf, 400, offset + 46, 190, 34, fill=NAVY)
    _logo(pdf, offset)
    _text(pdf, "DIGIT-LABORAL", 180, offset + 55, 220,
          font="Helvetica-Bold", size=10)
    _text(pdf, "Liquidación emitida por el empleador", 180, offset + 69, 220, size=6.5)
    _text(pdf, "LIQUIDACIÓN DE AGUINALDO", 410, offset + 51, 174,
          size=11, color=WHITE)
    _text(pdf, f"N° {model['code']}", 410, offset + 67, 175, size=8,
          color=WHITE)
    _text(pdf, name, 415, offset + 81, 160, font="Helvetica-Bold",
          size=8, color=WHITE)

    # Source's original 10-pt-high double-column employer/worker grid.
    for top, left_head, right_head, left_value, right_value in (
        (94, "EMPLEADOR", "RUC N°", model["employer_name"], model["employer_ruc"]),
        (114, "NOMBRE Y APELLIDO DEL TRABAJADOR", "C.I. N°",
         model["employee_name"], model["employee_ci"]),
    ):
        _heading(pdf, left_head, 30, offset + top, 420)
        _heading(pdf, right_head, 450, offset + top, 130)
        _value(pdf, left_value, 30, offset + top + 10, 420)
        _value(pdf, right_value, 450, offset + top + 10, 130)

    _heading(pdf, "FORMA DE PAGO", 30, offset + 134, 280)
    _heading(pdf, "FECHA Y HORA DE EMISIÓN", 310, offset + 134, 270)
    payment_method = model["payment_method"] or "NO REGISTRADA"
    issued = _issue_datetime(model.get("created_at"))
    _value(pdf, payment_method, 30, offset + 144, 280)
    _value(pdf, issued, 310, offset + 144, 270)

    _heading(pdf, "CONCEPTO", 30, offset + 154, 280)
    _heading(pdf, "MONTO EN GS.", 310, offset + 154, 270)
    _heading(pdf, "INGRESOS", 30, offset + 164, 80)
    exercise = model["exercise"] if model["exercise"] is not None else "NO INFORMADO"
    _value(pdf, f"Pago de aguinaldo - Periodo {exercise}", 110, offset + 164, 200)
    _value(pdf, _money(model["amount"]), 310, offset + 164, 270)

    _heading(pdf, "MONTO TOTAL DE INGRESO", 30, offset + 184, 280)
    _value(pdf, _money(model["amount"]), 310, offset + 184, 270)

    # Two signing boxes and labels retain the model's original measurements;
    # the QR at x460..576 has been removed and is never generated.
    for x, width, title in (
        (30, 204, "FIRMA DEL EMPLEADOR"),
        (250, 200, "FIRMA DEL EMPLEADO"),
    ):
        _draw_rect(pdf, x, offset + 204, width, 60, border=True)
        _draw_rect(pdf, x, offset + 274, width, 19, fill=NAVY, border=True)
        _text(pdf, title, x + 2, offset + 276, width - 4,
              font="Helvetica-Bold", size=6, color=WHITE)

    # Keep only actual payment information, when documented.
    if model.get("payment_date"):
        _text(pdf, "Fecha efectiva de pago: "+model["payment_date"].strftime("%d/%m/%Y"),
              310, offset + 300, 270, size=7)
    _text(pdf, "Original: Empleador." if name == "ORIGINAL" else "Duplicado: Trabajador",
          30, offset + 311, 300, font="Helvetica-Bold", size=8)

    if model.get("annulled"):
        pdf.saveState()
        pdf.setFillColor(RED)
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(460, HEIGHT - offset - 248, "ANULADO")
        pdf.restoreState()


def build_aguinaldo_receipt_pdf(model):
    """The preview, download and print links consume these identical bytes."""
    stream = BytesIO()
    pdf = canvas.Canvas(stream, pagesize=PAGE_SIZE, pageCompression=1, invariant=1)
    pdf.setTitle(f"Liquidación de aguinaldo N° {model['code']} | Digit Laboral")
    pdf.setAuthor("DIGIT-LABORAL")
    _copy(pdf, model, 0, "ORIGINAL")
    _copy(pdf, model, COPY_OFFSET, "COPIA")
    pdf.showPage()
    pdf.save()
    return stream.getvalue()
