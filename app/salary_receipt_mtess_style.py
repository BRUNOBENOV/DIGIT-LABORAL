"""Recibo DIGIT-LABORAL sobre plantilla visual del MTESS aportada por el usuario.

La plantilla no contiene identidad de terceros, QR ni numeración oficial.
Cada página identifica expresamente la emisión interna; nunca es comprobante REOP.
"""
from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
from typing import Any

import fitz

BASE = Path(__file__).resolve().parent / "assets" / "mtess_salary_receipt_blank.b64"
NAVY = (40 / 255, 74 / 255, 107 / 255)
RED = (151 / 255, 30 / 255, 27 / 255)
BLACK = (0, 0, 0)
WHITE = (1, 1, 1)


def _gs(n: Any) -> str:
    return f"{int(n or 0):,}".replace(",", ".")


def _put(page, text, rect, *, size=9.5, color=BLACK, center=False, bold=False):
    if text is None or not str(text).strip():
        return
    value = str(text)
    bounds = fitz.Rect(rect)
    font = "hebo" if bold else "helv"
    current = size
    while current > 6.0 and fitz.get_text_length(value, fontname=font, fontsize=current) > bounds.width - 4:
        current -= 0.3
    width = fitz.get_text_length(value, fontname=font, fontsize=current)
    left = bounds.x0 + (max(0, bounds.width - width) / 2 if center else 2)
    page.insert_text((left, bounds.y0 + (bounds.height + current) / 2 - 1),
                     value, fontsize=current, fontname=font, color=color, overlay=True)


def _positive(values):
    return [r for r in (values or []) if isinstance(r, dict) and int(r.get("amount") or 0) > 0]


def _receipt_label(value, width):
    """Keep long concept descriptions inside their cell; annex retains full text."""
    value = " ".join(str(value or "Concepto").split())
    if fitz.get_text_length(value, fontname="helv", fontsize=8) <= width - 4:
        return value
    while value and fitz.get_text_length(value + "...", fontname="helv", fontsize=8) > width - 4:
        value = value[:-1]
    return value.rstrip() + "..."


def _draw_itemized_body(page, model):
    """Extend only the lower half of the existing receipt; never recalculate."""
    # Remove original aggregate labels and borders visually, keeping the validated
    # header, period, issue date, and attendance cells exactly as before.
    area = fitz.Rect(15, 310, 580, 820)
    page.add_redact_annot(area, fill=WHITE)
    page.apply_redactions(images=0, graphics=0, text=0)
    page.draw_rect(area, fill=WHITE, color=None, overlay=True)
    left, income_x, deduction_x, right = 20, 350, 462, 574
    y = 315
    page.draw_rect(fitz.Rect(left, y, right, y + 18), fill=NAVY, color=BLACK, width=.5)
    for text, x0, x1 in (("CONCEPTO", left, income_x),
                         ("INGRESOS (Gs.)", income_x, deduction_x),
                         ("EGRESOS (Gs.)", deduction_x, right)):
        _put(page, text, (x0, y, x1, y + 18), size=8.5, color=WHITE, center=True, bold=True)
    y += 18

    rows = [("earnings", r) for r in _positive(model.get("earnings"))]
    rows += [("deductions", r) for r in _positive(model.get("deductions"))]
    max_rows = 16
    shown = rows if len(rows) <= max_rows else rows[:max_rows - 1] + [("overflow", {})]
    for index, (kind, row) in enumerate(shown):
        fill = (0.96, 0.97, 0.98) if index % 2 == 0 else WHITE
        page.draw_rect(fitz.Rect(left, y, right, y + 16), fill=fill, color=BLACK, width=.45)
        for x in (income_x, deduction_x):
            page.draw_line(fitz.Point(x, y), fitz.Point(x, y + 16), color=BLACK, width=.45)
        if kind == "overflow":
            _put(page, "Otros conceptos: ver anexo completo", (left + 3, y, income_x - 2, y + 16), size=8, bold=True)
        else:
            _put(page, _receipt_label(row.get("label"), income_x - left - 6),
                 (left + 3, y, income_x - 2, y + 16), size=8)
            x0, x1 = (income_x, deduction_x) if kind == "earnings" else (deduction_x, right)
            _put(page, _gs(row.get("amount")), (x0, y, x1, y + 16), size=9, center=True)
        y += 16

    # Use persisted totals, including when an older record has an inconsistent
    # sum of itemized rows. Neither this view nor its annex changes the source.
    y += 8
    for label, key in (("MONTO TOTAL DE INGRESOS", "gross"),
                       ("MONTO TOTAL DE EGRESOS", "discounts"),
                       ("MONTO TOTAL A COBRAR", "net")):
        page.draw_rect(fitz.Rect(left, y, income_x, y + 18), fill=NAVY, color=BLACK, width=.5)
        page.draw_rect(fitz.Rect(income_x, y, right, y + 18), fill=WHITE, color=BLACK, width=.5)
        _put(page, label, (left + 3, y, income_x, y + 18), size=9, color=WHITE, bold=True)
        _put(page, _gs(model.get(key)), (income_x, y, right, y + 18), size=10, bold=True, center=True)
        y += 18

    y += 10
    middle = (left + right) / 2
    for x0, x1, label in ((left, middle - 3, "FIRMA DEL EMPLEADOR"),
                          (middle + 3, right, "FIRMA DEL EMPLEADO")):
        page.draw_rect(fitz.Rect(x0, y, x1, y + 60), color=BLACK, width=.6, fill=WHITE)
        page.draw_rect(fitz.Rect(x0, y, x1, y + 15), color=BLACK, width=.5, fill=NAVY)
        _put(page, label, (x0, y, x1, y + 15), size=8.5, color=WHITE, center=True, bold=True)
    y += 67
    if model.get("payroll_receipt_status"):
        _put(page, model["payroll_receipt_status"], (left, y, right, y + 12), size=8.5)
        y += 13
    _put(page, "Fecha efectiva de pago: " + (model.get("payment_date_display") or "No registrada"),
         (left, y, right, y + 12), size=8.5)
    y += 15
    if model.get("is_annulled"):
        page.draw_rect(fitz.Rect(left, y, right, y + 17), fill=RED, color=None)
        _put(page, "ANULADO · COPIA HISTÓRICA · NO UTILIZAR COMO RECIBO VIGENTE",
             (left + 3, y, right - 3, y + 17), size=9, color=WHITE, center=True, bold=True)


def _append_concept_annex(result, model):
    """Preserve every saved itemized component when a category exceeds one row."""
    items = [("INGRESOS", r) for r in model.get("earnings", []) if isinstance(r, dict)]
    items += [("EGRESOS", r) for r in model.get("deductions", []) if isinstance(r, dict)]
    page = None
    y = 0
    for i, (kind, row) in enumerate(items):
        if page is None or y > 755:
            page = result.new_page(width=595, height=842)
            page.draw_rect(fitz.Rect(20, 20, 575, 68), fill=NAVY, color=None)
            _put(page, "ANEXO DE CONCEPTOS · DIGIT-LABORAL", (25, 27, 570, 48), size=13, color=WHITE, bold=True)
            _put(page, f"N.º {model.get('code', '')} · DOCUMENTO INTERNO NO OFICIAL",
                 (25, 47, 570, 64), size=9, color=WHITE)
            _put(page, "Detalle asociado al Original y Duplicado. Importes del cálculo guardado.",
                 (25, 75, 570, 96), size=9)
            if model.get("is_annulled"):
                page.draw_rect(fitz.Rect(20, 98, 575, 116), color=None, fill=RED)
                _put(page, "ANULADO · COPIA HISTÓRICA · NO UTILIZAR COMO RECIBO VIGENTE",
                     (24, 98, 571, 116), size=10, color=WHITE, center=True, bold=True)
                y = 128
            else:
                y = 112
        page.draw_rect(fitz.Rect(20, y, 575, y + 25), color=BLACK, width=.55)
        page.draw_line(fitz.Point(95, y), fitz.Point(95, y + 25), color=BLACK, width=.55)
        page.draw_line(fitz.Point(450, y), fitz.Point(450, y + 25), color=BLACK, width=.55)
        _put(page, kind, (22, y + 3, 92, y + 23), size=8, bold=True)
        _put(page, str(row.get("label") or "Concepto"), (98, y + 3, 447, y + 23), size=9)
        _put(page, _gs(row.get("amount")), (453, y + 3, 572, y + 23), size=9)
        y += 25
    if page is not None:
        y += 12
        for label, value in (("TOTAL INGRESOS", "gross"), ("TOTAL EGRESOS", "discounts"), ("NETO", "net")):
            _put(page, label, (25, y, 255, y + 17), size=9, bold=True)
            _put(page, _gs(model.get(value)), (451, y, 570, y + 17), size=9)
            y += 18


def build_mtess_style_salary_pdf(model: dict[str, Any]) -> bytes:
    template_data = base64.b64decode(BASE.read_text(encoding="ascii").strip(), validate=True)
    source = fitz.open(stream=template_data, filetype="pdf")
    result = fitz.open()
    try:
        for label in ("ORIGINAL", "DUPLICADO"):
            result.insert_pdf(source, from_page=0, to_page=0)
            page = result[-1]
            if label == "DUPLICADO":
                # Remove the embedded ORIGINAL word (not merely cover it visually).
                page.add_redact_annot(fitz.Rect(399, 82, 580, 102), fill=RED)
                page.apply_redactions(images=0, graphics=0, text=0)
                _put(page, label, (404, 84, 515, 100), size=8, color=WHITE, bold=True)
            # The source already excludes the QR. Remove any residual third-box border.
            page.add_redact_annot(fitz.Rect(447, 456, 579, 572), fill=WHITE)
            page.apply_redactions(images=0, graphics=0, text=0)
            _put(page, "DIGIT-LABORAL · RECIBO INTERNO", (430, 54.5, 570, 64.5), size=7, color=WHITE)
            _put(page, str(model.get("code") or ""), (430, 64.5, 570, 75), size=9, color=WHITE)
            _put(page, model.get("employer_name"), (20, 122.5, 438, 143), size=10)
            _put(page, model.get("employer_ruc"), (439, 122.5, 571, 143), size=10)
            _put(page, model.get("employee_name"), (20, 172.5, 438, 193), size=10)
            _put(page, model.get("employee_ci"), (439, 172.5, 571, 193), size=10)
            # Distinguish the saved issue timestamp from actual payment evidence.
            page.add_redact_annot(fitz.Rect(320, 204, 438, 221), fill=NAVY)
            page.apply_redactions(images=0, graphics=0, text=0)
            _put(page, "FECHA DE EMISIÓN", (320, 204, 438, 221), size=8.5, color=WHITE, bold=True, center=True)
            for key, box in [
                ("period_from_mtess_display", (79, 222.5, 199, 243)),
                ("period_to_mtess_display", (199, 222.5, 319, 243)),
                ("issued_datetime_display", (319, 222.5, 439, 243)),
                ("payment_method", (439, 222.5, 573, 243)),
            ]:
                fallback = model.get(key.replace("_mtess", ""))
                _put(page, model.get(key) or fallback or "No registrado", box, size=9)
            for key, box in [
                ("hours_worked_display", (106, 253, 192, 303)),
                ("days_worked_display", (301, 253, 383, 303)),
                ("pieces_or_tasks_display", (482, 253, 574, 303)),
            ]:
                _put(page, model.get(key) or "No registrado", box, size=10, center=True)
            # Keep the existing one-concept layout; only expand when several saved
            # concepts require the detail shown in the MTESS practical guide.
            if len(_positive(model.get("earnings"))) > 1 or len(_positive(model.get("deductions"))) > 1:
                _draw_itemized_body(page, model)
                continue
            for kind, rect, amount_box, total in [
                ("earnings", (101, 333, 300, 353), (301, 333, 428, 353), "gross"),
                ("deductions", (101, 353, 300, 373), (430, 353, 571, 373), "discounts"),
            ]:
                rows = _positive(model.get(kind))
                if not rows:
                    _put(page, "Sin conceptos registrados", rect, size=8.4)
                elif len(rows) == 1:
                    _put(page, rows[0].get("label"), rect, size=9)
                    _put(page, _gs(rows[0].get("amount")), amount_box, size=9)
                else:
                    _put(page, f"{len(rows)} conceptos (detalle en anexo)", rect, size=8)
                    _put(page, _gs(model.get(total)), amount_box, size=9)
            for key, rect in [
                ("gross", (300, 383, 569, 402)),
                ("discounts", (300, 403, 569, 422)),
                ("net", (300, 423, 569, 442)),
            ]:
                _put(page, _gs(model.get(key)), rect, size=10)
            if model.get("payroll_receipt_status"):
                _put(page, model["payroll_receipt_status"], (20, 606, 572, 623), size=8.5)
            _put(page, "Fecha efectiva de pago: " + (model.get("payment_date_display") or "No registrada"),
                 (20, 621, 572, 632), size=8.5)
            if model.get("is_annulled"):
                page.draw_rect(fitz.Rect(20, 633, 572, 650), fill=RED, color=None)
                _put(page, "ANULADO · COPIA HISTÓRICA · NO UTILIZAR COMO RECIBO VIGENTE",
                     (26, 633, 566, 650), size=10, color=WHITE, center=True, bold=True)

        # Only make annex pages when the original reference has insufficient rows.
        if len(_positive(model.get("earnings"))) > 1 or len(_positive(model.get("deductions"))) > 1:
            _append_concept_annex(result, model)
        return result.tobytes(garbage=4, deflate=True)
    finally:
        result.close()
        source.close()
