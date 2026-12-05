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


def _draw_itemized_receipt_body(page, model):
    """Keep the original REOP column structure; expand rows, not annexes."""
    groups = [("INGRESOS", _positive(model.get("earnings")), "gross"),
              ("EGRESOS", _positive(model.get("deductions")), "discounts")]
    count = sum(max(1, len(rows)) for _, rows, _ in groups)
    overflow = count > 12
    if overflow:
        groups = [(kind, rows if len(rows) <= 1 else [
            {"label": f"{len(rows)} conceptos (detalle en anexo)", "amount": model.get(total, 0)}], total)
            for kind, rows, total in groups]
        count = sum(max(1, len(rows)) for _, rows, _ in groups)
    h = 20 if count <= 8 else 16
    # Remove the fixed two-row body and its original footer before rebuilding.
    page.add_redact_annot(fitz.Rect(19, 312, 580, 655), fill=WHITE)
    page.apply_redactions(images=0, graphics=0, text=0)

    def cell(x0, y0, x1, y1, value="", blue=False, bold=False, center=False, size=9):
        page.draw_rect(fitz.Rect(x0,y0,x1,y1), color=BLACK, fill=NAVY if blue else WHITE, width=.65)
        _put(page, value, (x0+1,y0,x1-1,y1), size=size,
             color=WHITE if blue else BLACK, bold=bold, center=center)

    y = 313
    cell(20,y,300,y+20,"CONCEPTO",True,True,True)
    cell(300,y,430,y+20,"MONTO EN GS.",True,True,True)
    cell(430,y,574,y+20,"MONTO EN GS.",True,True,True)
    y += 20
    for kind, rows, _ in groups:
        rows = rows or [{"label":"Sin conceptos registrados","amount":0}]
        cell(20,y,101,y+h*len(rows),kind,True,True)
        for row in rows:
            cell(101,y,300,y+h,row.get("label","Concepto"))
            amount = _gs(row.get("amount")) if row.get("amount") else ""
            cell(300,y,430,y+h,amount if kind=="INGRESOS" else "")
            cell(430,y,574,y+h,amount if kind=="EGRESOS" else "")
            y += h
    y += 10
    for label,key in (("MONTO TOTAL DE INGRESO","gross"),
                      ("MONTO TOTAL DE EGRESO","discounts"),
                      ("MONTO TOTAL A COBRAR","net")):
        cell(20,y,300,y+20,label,True,True)
        cell(300,y,574,y+20,_gs(model.get(key)),size=10)
        y += 20
    y += 13
    signature_h = 65 if count <= 8 else 49
    for x0,x1,label in ((20,225,"FIRMA DEL EMPLEADOR"),(240,445,"FIRMA DEL EMPLEADO")):
        cell(x0,y,x1,y+signature_h)
        cell(x0,y+signature_h+9,x1,y+signature_h+31,label,True,True)
    y += signature_h+40
    _put(page,"Original: Empleador. Duplicado: Trabajador.",(20,y,574,y+13),size=8.5,bold=True)
    y += 14
    if model.get("payment_date_display") not in (None,"","No registrada"):
        _put(page,"Fecha efectiva de pago: "+model["payment_date_display"],(20,y,574,y+13),size=8.5)
    else:
        _put(page,"Fecha efectiva de pago: No registrada",(20,y,574,y+13),size=8.5)
    y += 14
    if model.get("overtime_hours_pending"):
        _put(page,"Total de horas pendiente: verificá la cantidad de horas extraordinarias.",(20,y,574,y+13),size=8.5)
        y += 14
    if model.get("payroll_receipt_status"):
        _put(page,model["payroll_receipt_status"],(20,y,574,y+13),size=8)
        y += 14
    if model.get("is_annulled"):
        page.draw_rect(fitz.Rect(20,y,574,y+17),fill=RED,color=None)
        _put(page,"ANULADO · COPIA HISTÓRICA · NO UTILIZAR COMO RECIBO VIGENTE",
             (24,y,570,y+17),size=9,color=WHITE,bold=True,center=True)
    return overflow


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
            _put(page, "DIGIT-LABORAL · RECIBO NO OFICIAL", (430, 54.5, 570, 64.5), size=7, color=WHITE)
            _put(page, str(model.get("code") or ""), (430, 64.5, 570, 75), size=9, color=WHITE)
            _put(page, model.get("employer_name"), (20, 122.5, 438, 143), size=10)
            _put(page, model.get("employer_ruc"), (439, 122.5, 571, 143), size=10)
            _put(page, model.get("employee_name"), (20, 172.5, 438, 193), size=10)
            _put(page, model.get("employee_ci"), (439, 172.5, 571, 193), size=10)
            # Distinguish the saved issue timestamp from actual payment evidence.
            date_labels = page.search_for("FECHA")
            if date_labels:
                bounds = date_labels[0]
                page.add_redact_annot(bounds, fill=NAVY)
                page.apply_redactions(images=0, graphics=0, text=0)
                _put(page, "FECHA DE EMISIÓN", (320, bounds.y0, 438, bounds.y1),
                     size=8.5, color=WHITE, bold=True, center=True)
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
            overflow = _draw_itemized_receipt_body(page, model)

        if overflow:
            _append_concept_annex(result, model)
        return result.tobytes(garbage=4, deflate=True)
    finally:
        result.close()
        source.close()
