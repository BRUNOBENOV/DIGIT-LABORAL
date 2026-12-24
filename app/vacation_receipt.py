"""Employer vacation documents built from one saved movement. No posting."""
from datetime import date
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

from .document_export import format_date_long_es, format_gs, number_to_words_es
from .receipt_brand import company_logo
from .vacation_control import ACTIVE_GO, INACTIVE
from .vacation_planning import adjacent_workday

W, H = A4
NAVY = colors.HexColor("#24486E")
RED = colors.HexColor("#911E1B")
INK = colors.HexColor("#162734")
PALE = colors.HexColor("#EEF2F5")
RULE = colors.HexColor("#94A5B5")
WHITE = colors.white
WEEK = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def _date(value):
    try:
        return value if isinstance(value, date) else date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _dt(value):
    return value.strftime("%d/%m/%Y") if value else "Por definir"


def _amount(value):
    return value if type(value) is int and value >= 0 else None


def _row(pdf, text, x, y, width, *, size=9, bold=False, color=INK, align="left"):
    value = " ".join(str(text or "—").split())
    font = "Helvetica-Bold" if bold else "Helvetica"
    length = stringWidth(value, font, size)
    if length > width:
        size = max(6, size * width / length)
        if stringWidth(value, font, size) > width:
            while value and stringWidth(value+"...", font, size) > width:
                value = value[:-1]
            value += "..."
    pdf.setFillColor(color)
    pdf.setFont(font, size)
    if align == "right":
        pdf.drawRightString(x+width, H-y, value)
    elif align == "center":
        pdf.drawCentredString(x+width/2, H-y, value)
    else:
        pdf.drawString(x, H-y, value)


def _box(pdf, x, y, w, h, fill, border=False):
    pdf.setFillColor(fill)
    pdf.setLineWidth(.45)
    pdf.setStrokeColor(RULE)
    pdf.rect(x, H-y-h, w, h, fill=1, stroke=int(border))


def _sign(pdf, x, y, w, label, caption=""):
    pdf.setStrokeColor(INK)
    pdf.setLineWidth(.6)
    pdf.line(x, H-y, x+w, H-y)
    _row(pdf, label, x, y+13, w, bold=True, size=8, align="center", color=NAVY)
    if caption:
        _row(pdf, caption, x, y+26, w, size=8.5, align="center")


def _facts(item, context, payload, today):
    paper = payload.get("vacation_document")
    paper = paper if isinstance(paper, dict) else {}
    start, end = item.start_date, item.end_date
    back = _date(paper.get("return_date"))
    if not back or not end or back <= end:
        back = adjacent_workday(end, 1)
    planned = _date(paper.get("planned_payment_date"))
    if not start or (planned and planned >= start):
        planned = None
    a, b = context.get("period_from"), context.get("period_to")
    period = f"{a.year}/{b.year}" if a and b else f"{item.period_year} · verificar período"
    annual = _amount(paper.get("annual_days")) if a and b else None
    actual = bool(item.payment_date and item.payment_date <= today and item.status in ACTIVE_GO
                  and item.paid_amount and item.paid_amount > 0)
    gross = item.paid_amount if actual else _amount(payload.get("proposed_amount"))
    snapshot = payload.get("salary_payment_allocation") or {}
    # Retentions are usable only for the exact supported payment, never inferred from salary.
    matches = bool(actual and start and end and isinstance(snapshot, dict)
                   and snapshot.get("vacation_id") == item.id and snapshot.get("paid_amount") == gross
                   and snapshot.get("payment_date") == item.payment_date.isoformat()
                   and snapshot.get("start") == start.isoformat() and snapshot.get("end") == end.isoformat())
    ips = _amount(snapshot.get("ordinary_ips_withheld", 0)) if matches else None
    if ips:
        from .vacation_payment_offset import ordinary_ips_credit
        ordinary = _amount(snapshot.get("ordinary_amount"))
        if (not str(snapshot.get("ips_evidence") or "").strip() or not ordinary
                or ordinary > gross or ips != ordinary_ips_credit(ordinary)):
            ips = None
    inconsistent = bool(actual and snapshot and ips is None)
    net = gross - (ips or 0) if gross is not None and (not actual or ips is not None) else None
    issue = ""
    stale = (payload.get("period_year") not in (None, item.period_year)
             or (start and payload.get("start_date") not in (None, "", start.isoformat()))
             or (end and payload.get("end_date") not in (None, "", end.isoformat())))
    if item.status in INACTIVE:
        issue = f"{item.status.upper()} · Sin vigencia"
    elif stale:
        issue = "REVISAR · Las fechas difieren de la comunicación"
        annual, planned, back, gross, ips, net = None, None, None, None, None, None
    elif item.status not in ACTIVE_GO:
        issue = "BORRADOR · Pendiente de aprobación"
    elif not (start and end and start <= end and item.entitled_days and a and b):
        issue = "BORRADOR · Revisar período y fechas"
    elif inconsistent:
        issue = "REVISAR · Retención sin conciliar"
    elif payload.get("planned_days") is not None and payload["planned_days"] != item.entitled_days:
        issue = "REVISAR · Días distintos del calendario de referencia"
    return dict(back=back, planned=planned, period=period, annual=annual,
                monthly=None if stale else _amount(paper.get("monthly_salary")), admission=context.get("admission"),
                notice=_date(payload.get("notice_date")), actual=actual, gross=gross, ips=ips, net=net,
                method=payload.get("payment_method") or "No registrada", issue=issue,
                double=payload.get("proposed_factor") == 2 and gross == payload.get("proposed_amount"),
                daily=None if stale else payload.get("proposed_daily_base"))


def _notice(pdf, item, f, logo):
    employee = item.employee
    company = employee.company
    brand = company.branding
    signer = getattr(brand, "signature_name", None) or company.legal_representative or company.owner_name
    role = getattr(brand, "signature_title", None) or "Empleador"
    if logo:
        pdf.drawImage(logo, 43, H-101, width=132, height=52, preserveAspectRatio=True)
    _row(pdf, company.legal_name, 186, 64, 365, size=16, color=NAVY, bold=True)
    details = "   ·   ".join(v for v in (f"RUC {company.ruc or '____________'}", company.address, company.phone) if v)
    _row(pdf, details, 186, 82, 365, size=9)
    _row(pdf, f"{role} · {signer}" if signer else f"DL-VAC-{item.id}", 186, 97, 365, size=9)
    _box(pdf, 44, 118, 507, 2, NAVY)
    _box(pdf, 453, 118, 98, 2, RED)
    _row(pdf, "NOTIFICACIÓN DE VACACIONES", 44, 165, 507, size=18, bold=True, color=NAVY, align="center")
    place = company.city or "___________________"
    notice = format_date_long_es(f["notice"]) or "____ / ____ / ________"
    _row(pdf, f"{place}, {notice}", 44, 198, 507, size=11, align="right")
    _box(pdf, 44, 219, 507, 86, PALE)
    _row(pdf, employee.full_name, 57, 242, 477, size=12, bold=True)
    _row(pdf, f"C.I. N° {employee.document_number or '____________'}", 57, 262, 210, size=10)
    _row(pdf, "Ingreso   " + _dt(f["admission"]), 282, 262, 253, size=10)
    _row(pdf, f"Período de referencia   {f['period']}", 57, 284, 221, size=10)
    right = f"{f['annual']} días hábiles" if f["annual"] else "Por verificar"
    _row(pdf, "Derecho anual   " + right, 282, 284, 253, size=10)
    days = int(item.entitled_days or 0)
    live = not f["issue"] and f["notice"]
    label = f["issue"] or ("BORRADOR · Falta fecha de comunicación" if not live else "")
    if label:
        _row(pdf, label, 44, 326, 507, bold=True, color=RED, size=10)
    action = "comunica el otorgamiento de" if live else "detalla la propuesta de"
    span = ""
    if item.start_date and item.end_date:
        span = f", desde el {format_date_long_es(item.start_date)} hasta el {format_date_long_es(item.end_date)}, inclusive"
    quantity = "1 (un) día hábil" if days == 1 else f"{days} ({number_to_words_es(days)}) días hábiles"
    paragraphs = [f"Por la presente, {company.legal_name} {action} {quantity} de vacaciones remuneradas{span}."]
    if f["annual"] and 0 < days < f["annual"]:
        paragraphs.append("Este descanso corresponde a una parte del derecho anual. Se mantienen los saldos que correspondan al período indicado.")
    if f["back"]:
        back = f["back"]
        paragraphs.append(f"El reintegro a las actividades está previsto para el {WEEK[back.weekday()]} {format_date_long_es(back)}.")
    if f["planned"]:
        paragraphs.append(f"Fecha prevista de pago de la remuneración vacacional: {format_date_long_es(f['planned'])}.")
    elif f["actual"]:
        paragraphs.append("Fecha registrada de pago: " + format_date_long_es(item.payment_date) + ".")
    paragraphs.append("La firma del trabajador deja constancia de la recepción de esta comunicación.")
    style = ParagraphStyle("notice", fontName="Helvetica", fontSize=11.2, leading=17, textColor=INK)
    y = 347 if label else 334
    for text in paragraphs:
        paragraph = Paragraph(escape(text), style)
        _, height = paragraph.wrap(507, H)
        paragraph.drawOn(pdf, 44, H-y-height)
        y += height + 13
    _row(pdf, "Fecha de recepción efectiva    ______ / ______ / __________", 44, 632, 507, size=10.5)
    _sign(pdf, 53, 728, 211, "FIRMA DEL EMPLEADOR", f"{signer} · {role}" if signer else "Aclaración")
    _sign(pdf, 333, 728, 211, "FIRMA DEL TRABAJADOR", employee.full_name)
    _row(pdf, f"DL-VAC-{item.id}   ·   DIGIT-LABORAL", 44, 805, 507, size=7.5, color=NAVY)


def _receipt(pdf, item, f, logo, copy):
    employee, company = item.employee, item.employee.company
    _box(pdf, 30, 25, 535, 54, PALE)
    if logo:
        pdf.drawImage(logo, 32, H-76, width=120, height=48, preserveAspectRatio=True)
    _row(pdf, company.legal_name, 160, 43, 208, size=10.5, color=NAVY, bold=True)
    _row(pdf, f"RUC {company.ruc or '____________'}", 160, 58, 208, size=8.5)
    _row(pdf, " · ".join(x for x in (company.city, company.phone) if x) or "Emisión del empleador", 160, 71, 208, size=8)
    _box(pdf, 384, 21, 181, 62, RED)
    _box(pdf, 374, 27, 191, 40, NAVY)
    _row(pdf, "RECIBO DE VACACIONES", 384, 44, 174, color=WHITE, bold=True, size=11)
    _row(pdf, f"N° DL-VAC-{item.id}", 384, 58, 174, color=WHITE)
    _row(pdf, copy, 391, 78, 168, color=WHITE, size=8, bold=True)

    def cell(x, y, w, value, *, head=False, emph=False, right=False):
        _box(pdf, x, y, w, 15, NAVY if head else PALE if emph else WHITE, True)
        _row(pdf, value, x+5, y+10.5, w-10, size=7.8 if head else 8.8, bold=head or emph,
             color=WHITE if head else INK, align="right" if right else "left")

    for x, width, label, value in [
        (30, 370, "NOMBRE Y APELLIDO DEL TRABAJADOR", employee.full_name),
        (400, 165, "C.I. N°", employee.document_number),
    ]:
        cell(x, 89, width, label, head=True)
        cell(x, 104, width, value)
    for x, width, label, value in [
        (30, 104, "PERÍODO", f["period"]), (134, 79, "DESDE", _dt(item.start_date)),
        (213, 79, "HASTA", _dt(item.end_date)), (292, 82, "REINTEGRO", _dt(f["back"])),
        (374, 90, "FORMA DE PAGO", f["method"]),
        (464, 101, "FECHA DE PAGO", _dt(item.payment_date) if f["actual"] else "Pendiente"),
    ]:
        cell(x, 119, width, label, head=True)
        cell(x, 134, width, value)
    base = "Salario mensual: Gs. " + format_gs(f["monthly"]) if f["monthly"] else ""
    if not base and f["daily"]:
        base = "Base diaria: Gs. " + str(f["daily"]).replace(".", ",")
    info = "    ·    ".join(x for x in (f"Días hábiles: {item.entitled_days}", base, employee.position) if x)
    _row(pdf, info, 32, 163, 530, size=8.8, bold=True)
    for x, w, label in [(30, 112, "RUBRO"), (142, 310, "CONCEPTO"), (452, 113, "IMPORTE (Gs.)")]:
        cell(x, 170, w, label, head=True, right=x == 452)
    description = f"Vacaciones remuneradas del período {f['period']}"
    if f["double"]:
        description += " · Incluye adicional por otorgamiento tardío"
    rows = [("INGRESOS", description, f["gross"]),
            ("DESCUENTOS", "Aporte obrero al IPS registrado", f["ips"]),
            ("", "Cuotas sindicales o cooperativas · Embargos · Otros", None),
            ("TOTALES", "Total de ingresos", f["gross"]),
            ("", "Total de descuentos registrados", f["ips"]),
            ("", "MONTO TOTAL A COBRAR" if f["actual"] else "MONTO ESTIMADO A COBRAR", f["net"])]
    for i, (group, concept, value) in enumerate(rows):
        y = 185 + i*15
        cell(30, y, 112, group or " ", emph=True)
        cell(142, y, 310, concept, emph=i == 5)
        cell(452, y, 113, format_gs(value) if value is not None else "—", right=True, emph=i == 5)
    if f["issue"] or not f["actual"]:
        line = (f["issue"] or "Propuesta de liquidación") + " · No acredita pago."
    elif f["ips"] is None:
        line = "Pago bruto registrado. Verificar retenciones y neto antes de firmar."
    else:
        line = f"Recibí Gs. {format_gs(f['net'])} por las vacaciones indicadas, en fecha {_dt(item.payment_date)}."
    _row(pdf, line, 31, 294, 530, size=9.2, color=RED if f["issue"] or not f["actual"] else NAVY, bold=True)
    _row(pdf, "El guion indica que no hay un importe registrado para ese concepto.", 31, 308, 530, size=7.6)
    _sign(pdf, 53, 361, 211, "FIRMA DEL EMPLEADOR")
    _sign(pdf, 333, 361, 211, "FIRMA Y ACLARACIÓN DEL TRABAJADOR")
    _row(pdf, "DIGIT-LABORAL", 31, 393, 160, size=7, color=NAVY)


def vacation_pdf(item, period_context, payload, *, kind="recibo", today=None):
    from .salary_month_defaults import current_date
    if kind not in {"recibo", "notificacion", "documentos"}:
        raise ValueError("Documento de vacaciones desconocido")
    return vacation_documents([(item, period_context, payload)], kind=kind, today=today or current_date())


def vacation_documents(records, *, kind, today):
    """Render only the supplied, authorized movements in the requested order."""
    company = records[0][0].employee.company
    if any(item.employee.company_id != company.id for item, _, _ in records):
        raise ValueError("Los movimientos deben ser de la misma empresa.")

    stream = BytesIO()
    pdf = Canvas(stream, pagesize=A4, pageCompression=1, invariant=1)
    pdf.setTitle("Vacaciones | Digit Laboral")
    pdf.setAuthor("DIGIT-LABORAL")
    raw = company_logo(company)
    logo = ImageReader(BytesIO(raw)) if raw else None
    for item, context, payload in records:
        facts = _facts(item, context, payload, today)
        if kind in {"documentos", "notificacion"}:
            _notice(pdf, item, facts, logo)
            pdf.showPage()
        if kind in {"documentos", "recibo"}:
            for i, label in enumerate(("ORIGINAL · Empleador", "DUPLICADO · Trabajador")):
                pdf.saveState()
                pdf.translate(0, -i*H/2)
                _receipt(pdf, item, facts, logo, label)
                pdf.restoreState()
            pdf.setDash(3, 4)
            pdf.setStrokeColor(RULE)
            pdf.line(30, H/2, W-30, H/2)
            pdf.showPage()
    pdf.save()
    return stream.getvalue()
