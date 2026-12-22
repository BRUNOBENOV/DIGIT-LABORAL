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

from .receipt_brand import receipt_logo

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
    value = " ".join(str(text).split())
    bounds = fitz.Rect(rect)
    font = "hebo" if bold else "helv"
    current = size
    while current > 6.0 and fitz.get_text_length(value, fontname=font, fontsize=current) > bounds.width - 4:
        current -= 0.3
    if fitz.get_text_length(value, fontname=font, fontsize=current) > bounds.width - 4:
        while value and fitz.get_text_length(value+"...", fontname=font, fontsize=current) > bounds.width - 4:
            value = value[:-1]
        value += "..."
    width = fitz.get_text_length(value, fontname=font, fontsize=current)
    left = bounds.x0 + (max(0, bounds.width - width) / 2 if center else 2)
    page.insert_text((left, bounds.y0 + (bounds.height + current) / 2 - 1),
                     value, fontsize=current, fontname=font, color=color, overlay=True)


def _positive(values):
    return [r for r in (values or []) if isinstance(r, dict) and int(r.get("amount") or 0) > 0]


def _concept_lines(label):
    """Wrap rather than truncate long saved concepts in the existing column."""
    words = str(label or "Concepto").split()
    lines = []
    line = ""
    width = 191
    for word in words:
        while fitz.get_text_length(word, fontname="helv", fontsize=9) > width:
            if line:
                lines.append(line)
                line = ""
            n = len(word)
            while fitz.get_text_length(word[:n], fontname="helv", fontsize=9) > width:
                n -= 1
            lines.append(word[:n])
            word = word[n:]
        candidate = (line + " " + word).strip()
        if line and fitz.get_text_length(candidate, fontname="helv", fontsize=9) > width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines or ["Concepto"]


def _receipt_pages(model):
    """Each copy contains its own full detail; no separate annex."""
    pages, rows, used = [], [], 0
    for kind, values in (("INGRESOS", model.get("earnings")), ("EGRESOS", model.get("deductions"))):
        for row in _positive(values) or [{"label": "Sin conceptos registrados", "amount": 0}]:
            lines = _concept_lines(row.get("label"))
            height = max(20, len(lines) * 11 + 6)
            if rows and (used + height > 240 or len(rows) >= 12):
                pages.append(rows)
                rows, used = [], 0
            rows.append((kind, row, lines, height))
            used += height
    if rows:
        pages.append(rows)
    return pages


def _draw_itemized_receipt_body(page, model, rows, *, final_page, copy_label, page_number, page_count):
    """Keep the existing REOP columns, extending each copy onto continuation pages."""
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
    from itertools import groupby
    for kind, group in groupby(rows, key=lambda entry: entry[0]):
        items = list(group)
        cell(20,y,101,y+sum(entry[3] for entry in items),kind,True,True)
        for _, row, lines, height in items:
            cell(101,y,300,y+height)
            for index, line in enumerate(lines):
                top = y + (height - len(lines) * 11) / 2 + index * 11
                _put(page,line,(102,top,299,top+11),size=9)
            amount = _gs(row.get("amount")) if row.get("amount") else ""
            cell(300,y,430,y+height,amount if kind=="INGRESOS" else "")
            cell(430,y,574,y+height,amount if kind=="EGRESOS" else "")
            y += height
    y += 10
    if not final_page:
        _put(page, f"{copy_label} · Página {page_number} de {page_count} · Continúa en la página siguiente",
             (20,y,574,y+15),size=9,bold=True)
        if model.get("is_annulled"):
            _put(page,"ANULADO · COPIA HISTÓRICA · NO UTILIZAR COMO RECIBO VIGENTE",
                 (20,y+18,574,y+35),size=9,color=RED,bold=True)
        return

    for label,key in (("MONTO TOTAL DE INGRESO","gross"),
                      ("MONTO TOTAL DE EGRESO","discounts"),
                      ("MONTO TOTAL A COBRAR","net")):
        cell(20,y,300,y+20,label,True,True)
        cell(300,y,574,y+20,_gs(model.get(key)),size=10)
        y += 20
    y += 13
    signature_h = 65 if sum(entry[3] for entry in rows) <= 160 else 49
    for x0,x1,label in ((20,225,"FIRMA DEL EMPLEADOR"),(240,445,"FIRMA DEL EMPLEADO")):
        cell(x0,y,x1,y+signature_h)
        cell(x0,y+signature_h+9,x1,y+signature_h+31,label,True,True)
    # The space to the right of the signatures is reserved for the optional
    # consultation link to the archived REOP receipt (not an official issuance).
    from .reop_receipt_qr import valid_reop_qr_url
    url = model.get("reop_consultation_url")
    if not model.get("is_annulled") and valid_reop_qr_url(url):
        import qrcode
        qr = qrcode.make(url, box_size=8, border=4)
        buffer = BytesIO()
        qr.save(buffer, format="PNG")
        bounds = fitz.Rect(463, y, 565, y+70)
        page.insert_image(bounds, stream=buffer.getvalue(), keep_proportion=True)
        _put(page, "Consulta REOP", (452,y+70,574,y+82), size=8,center=True)
        page.insert_link({"kind": fitz.LINK_URI, "from": bounds, "uri": url})
    y += signature_h+40
    _put(page,"Original: Empleador. Duplicado: Trabajador.",(20,y,574,y+13),size=8.5,bold=True)
    y += 14
    if model.get("payment_date_display") not in (None,"","No registrada"):
        _put(page,"Fecha efectiva de pago: "+model["payment_date_display"],(20,y,574,y+13),size=8.5)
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


def build_mtess_style_salary_pdf(model: dict[str, Any]) -> bytes:
    template_data = base64.b64decode(BASE.read_text(encoding="ascii").strip(), validate=True)
    source = fitz.open(stream=template_data, filetype="pdf")
    result = fitz.open()
    try:
        pages = _receipt_pages(model)
        # Remove the source identity once, before duplicating or adding a verified QR.
        header = source[0]
        header.add_redact_annot(fitz.Rect(19, 29, 389, 91), fill=WHITE)
        header.apply_redactions(images=1, graphics=0, text=0)
        try:
            logo = base64.b64decode(model.get("company_logo") or "", validate=True)
            if logo:
                fitz.Pixmap(logo)  # decode once to catch unreadable legacy images
        except (ValueError, TypeError, RuntimeError):
            logo = None
        if not logo:
            logo = receipt_logo(model.get("employer_name"))
        if logo:
            header.insert_image(fitz.Rect(30, 34, 159, 85), stream=logo, keep_proportion=True)
        _put(header, model.get("employer_name"), (168, 32, 384, 51), size=11, color=NAVY, bold=True)
        _put(header, "RUC " + str(model.get("employer_ruc") or "—"), (168, 51, 384, 66), size=9)
        if model.get("mtess_employer_number"):
            _put(header, "Patronal MTESS: " + str(model["mtess_employer_number"]), (168, 67, 384, 82), size=8)
        for label in ("ORIGINAL", "DUPLICADO"):
            for page_number, rows in enumerate(pages, start=1):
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
                _put(page, "DIGIT-LABORAL", (430, 54.5, 570, 64.5), size=7, color=WHITE)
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
                if model.get("payroll_calendar_preview"):
                    # A visible mark on every page prevents mistaking a forecast for attendance evidence.
                    _put(page, "PROVISORIO · ASISTENCIA Y PAGO NO CONFIRMADOS", (155, 29, 574, 45), size=9, color=RED, bold=True)
                if len(pages) > 1:
                    _put(page, f"Pág. {page_number}/{len(pages)}", (500,84,570,100),
                         size=8,color=WHITE,bold=True)
                _draw_itemized_receipt_body(page, model, rows,
                    final_page=page_number == len(pages), copy_label=label,
                    page_number=page_number, page_count=len(pages))

        return result.tobytes(garbage=4, deflate=True)
    finally:
        result.close()
        source.close()
