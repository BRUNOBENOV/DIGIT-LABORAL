"""Company-branded internal vacation payment receipt, original and duplicate."""
from io import BytesIO
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image, PageBreak
from xml.sax.saxutils import escape
from .logo_presentation import prepare_company_logo


def company_logo(company):
    b = getattr(company,"branding",None)
    if not b:
        return None
    return prepare_company_logo(getattr(b,"logo_bytes",None),fit=getattr(b,"logo_fit","contain"),scale=getattr(b,"logo_scale",100),
        alignment=getattr(b,"logo_alignment","center"),background=getattr(b,"logo_background","white"),purpose="letterhead")


def vacation_pdf(item, period_context, payload):
    employee, company = item.employee, item.employee.company
    output = BytesIO()
    doc = SimpleDocTemplate(output,pagesize=A4,leftMargin=42,rightMargin=42,topMargin=36,bottomMargin=36)
    styles = getSampleStyleSheet()
    def p(value,style="BodyText"):
        return Paragraph(escape(str(value if value is not None else "No registrado")),styles[style])
    def dt(value):
        return value.strftime("%d/%m/%Y") if value else "No registrada"
    def gs(value):
        return "Gs. "+f"{value:,}".replace(",",".") if value is not None else "Pendiente"
    from .salary_month_defaults import current_date
    allocation = payload.get("salary_payment_allocation") or {}
    paid = item.payment_date is not None and item.payment_date <= current_date() and item.paid_amount is not None and item.paid_amount>0 and item.payment_date is not None and item.status in {"Aprobada","Completada"}
    logo=company_logo(company)
    story=[]
    for copy in ("ORIGINAL · Empleador","DUPLICADO · Trabajador"):
        if story:
            story.append(PageBreak())
        if logo:
            story.append(Image(BytesIO(logo),width=125,height=62.5))
        story.extend([p(company.legal_name,"Title"),p("RUC: "+str(company.ruc or "—")+" | Patronal MTESS: "+str(company.mtess_employer_number or "—")),
            p("LIQUIDACIÓN DE VACACIONES","Heading1"),p(copy+" | DL-VAC-"+str(item.id)),Spacer(1,12)])
        rows=[("Trabajador",employee.full_name),("Cédula / legajo",str(employee.document_number)+" / "+str(employee.employee_code or "—")),
              ("Cargo",employee.position or "—"),("Fecha de ingreso",dt(employee.admission_date)),
              ("Período adquirido",dt(period_context.get("period_from"))+" al "+dt(period_context.get("period_to"))),
              ("Goce",dt(item.start_date)+" al "+dt(item.end_date)),("Días concedidos",item.entitled_days),
              ("Estado",item.status),("Solicitante",payload.get("applicant") or "No registrado"),
              ("Fecha de comunicación",payload.get("notice_date") or "No registrada"),
              ("Días hábiles calculados",payload.get("planned_days") if payload.get("planned_days") is not None else "Pendiente"),
              ("Base diaria de cálculo (Gs.)",payload.get("proposed_daily_base") or "No registrada"),
              ("Remuneración ordinaria",gs(payload["proposed_amount"] // 2) if payload.get("proposed_factor")==2 and isinstance(payload.get("proposed_amount"),int) and payload["proposed_amount"]%2==0 else gs(payload.get("proposed_amount")) if payload.get("proposed_factor")==1 else "Ver total calculado"),
              ("Adicional por otorgamiento tardío",gs(payload["proposed_amount"] // 2) if payload.get("proposed_factor")==2 and isinstance(payload.get("proposed_amount"),int) and payload["proposed_amount"]%2==0 else "Incluido en total (doble)" if payload.get("proposed_factor")==2 else "No aplicado" if payload.get("proposed_factor")==1 else "No registrado"),
              ("Total remuneración calculada",gs(payload.get("proposed_amount"))),
              ("Remuneración bruta documentada",gs(item.paid_amount) if paid else "No acreditado"),
              ("IPS obrero ordinario retenido",gs(allocation["ordinary_ips_withheld"]) if paid and allocation.get("ordinary_ips_withheld") else "No acreditado en este documento"),
              ("Respaldo IPS ordinario",allocation.get("ips_evidence") or "No registrado"),
              ("Fecha / forma de pago",dt(item.payment_date)+" / "+(payload.get("payment_method") or "No registrada") if paid else "Pendiente"),
              ("Observaciones",item.notes or "—")]
        table=Table([[p(a),p(b)] for a,b in rows],colWidths=[155,350])
        table.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("BACKGROUND",(0,0),(0,-1),colors.HexColor("#E8EFF8")),("LINEBELOW",(0,0),(-1,-1),.3,colors.HexColor("#CFD8E3")),("TOPPADDING",(0,0),(-1,-1),5),("BOTTOMPADDING",(0,0),(-1,-1),5)]))
        story.extend([table,Spacer(1,14),p("Pago registrado: sujeto a firma y comprobante." if paid else "Propuesta interna. No acredita pago."),Spacer(1,30),
            Table([[p("____________________________"),p("____________________________")],[p("Firma del empleador"),p("Firma del trabajador")]],colWidths=[252,252]),Spacer(1,10),
            p("Documento interno de Digit Laboral. No acredita presentación ante REOP.")])
    doc.build(story)
    return output.getvalue()
