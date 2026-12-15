from datetime import date
import fitz
import pytest
from sqlalchemy import select
from app.rei_pdf_salary import parse_rei_pdf, parse_rei_text
from app.portal_reconciliation import SnapshotError
from tests.test_labor_suite import web_case, token  # noqa: F401

HEADER = """INSTITUTO DE PREVISION SOCIAL   Detalle de Planilla
Declaracion Jurada de Salarios     Ide : 12345
RUC : 80000001
Nro Patronal: 0101-01-00001
Periodo : 1006 - NOVIEMBRE/2026
Can.Asegur: 2
Imponible : 3.449.866
"""
ROWS = """123456 1000001 PERSONA SINTETICA 3.044.000 30 3.044.000 NORMAL
123457 1000002 OTRO EJEMPLO 405.866 4 405.866 REPOSO
"""

def pdf(text):
    with fitz.open() as doc:
        page=doc.new_page(width=850,height=800)
        page.insert_text((30,30),text,fontsize=10)
        return doc.tobytes()

def test_parse_official_rei_pdf_and_preserve_declared_values():
    plan=parse_rei_pdf(pdf(HEADER+ROWS))
    assert plan["period"]=="2026-11"
    assert plan["total"]==3449866
    assert plan["rows"][1]["days_ips"]==4
    assert plan["rows"][1]["salary_real_ips"]==405866
    assert plan["rows"][1]["movement"]=="REPOSO"
    assert "hours_worked" not in plan["rows"][1]
    assert len(plan["sha256"])==64

def test_malformed_incomplete_or_duplicate_plan_rejected():
    for text in [HEADER+ROWS.splitlines()[0],
        (HEADER+ROWS).replace("3.449.866","3.449.865"),
        (HEADER+ROWS).replace("1000002","1000001"),
        (HEADER+ROWS).replace("NOVIEMBRE","DESCONOCIDO")]:
        with pytest.raises(SnapshotError):
            parse_rei_text(text)

def test_upload_matches_company_and_saves_ordinary_drafts_only_once(web_case,monkeypatch):
    from app.models import EmployeeComplianceProfile, CalculationRecord
    client,db,_,company,employee,_=web_case
    company.ips_employer_number="0101-01-00001"
    employee.admission_date=date(2020,1,1)
    employee.base_salary=3044000
    employee.payment_frequency="Mensual"
    employee.ips_contributor=True
    db.add(EmployeeComplianceProfile(employee_id=employee.id,salary_type="Mensual",
        shift="Diurno",daily_hours=8,weekly_hours=48))
    db.commit()
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,15))
    raw=pdf(HEADER+ROWS)
    url="/app/compliance/portal-reconciliation/importar-pdf"
    csrf=token(client,url)
    def send(**data):
        return client.post(url,files={"upload":("planilla.pdf",raw,"application/pdf")},
                           data={"csrf_token":csrf,**data},headers={"X-CSRF-Token":csrf})
    response=send()
    assert response.status_code==200,response.text
    preview=response.json()
    assert preview["ready"]==1,preview
    assert preview["rows"][0]["net"]==2770040
    assert preview["rows"][1]["issues"]
    assert not list(db.scalars(select(CalculationRecord)))
    assert send(confirm="yes",fingerprint="incorrect").status_code==409
    saved=send(confirm="yes",fingerprint=preview["fingerprint"])
    assert saved.status_code==200,saved.text
    assert len(saved.json()["created"])==1
    records=list(db.scalars(select(CalculationRecord)))
    assert len(records)==1
    assert records[0].status=="Borrador" and records[0].source=="Centro laboral"
    assert records[0].amount==2770040
    assert send(confirm="yes",fingerprint=preview["fingerprint"]).status_code==409


def test_rei_ruc_matches_missing_check_digit_only():
    from app.portal_reconciliation_routes import _rei_ruc_matches
    assert _rei_ruc_matches("80000001-0", "80000001")
    assert not _rei_ruc_matches("80000001-0", "80000001-1")
    assert not _rei_ruc_matches("80000002-0", "80000001")


def test_upload_errors_return_json_with_actionable_detail(web_case):
    client,db,_,company,employee,_=web_case
    url="/app/compliance/portal-reconciliation/importar-pdf"
    csrf=token(client,url)
    headers={"X-CSRF-Token":csrf,"Accept":"application/json"}
    invalid=client.post(url,files={"upload":("incorrecto.pdf",b"invalid","application/pdf")},headers=headers)
    assert invalid.status_code==422
    assert "PDF REI" in invalid.json()["detail"]
    missing=client.post(url,data={"confirm":""},headers=headers)
    assert missing.status_code==422
    assert "upload" in missing.json()["detail"]
    unknown=client.post(url,files={"upload":("planilla.pdf",pdf(HEADER+ROWS),"application/pdf")},headers=headers)
    assert unknown.status_code==422
    assert "Patronal IPS 0101-01-00001" in unknown.json()["detail"]
    assert "Mantenimientos" in unknown.json()["detail"]
    from app.models import CalculationRecord
    assert not list(db.scalars(select(CalculationRecord)))
    html=client.get(url).text
    assert 'data-keep-enabled="true"' in html
    assert '"Accept":"application/json"' in html
    assert 'id="reiResults" hidden' in html


def test_patronal_formats_keep_all_segments():
    from app.portal_reconciliation_routes import _rei_patronal_key, _rei_ruc_matches
    assert _rei_patronal_key("0905-61-00498") == _rei_patronal_key("905-61-498")
    assert _rei_patronal_key("0905-61-00498") == _rei_patronal_key("9056100498")
    assert _rei_patronal_key("0905-61-00498") != _rei_patronal_key("498")
    assert _rei_patronal_key("0905-61-00498") != _rei_patronal_key("0905-62-00498")
    assert _rei_ruc_matches("80.000.001-0", "80000001")
    assert not _rei_ruc_matches("80.000.001-0", "80000001-1")


def test_rei_identifies_branch_patronal_and_reports_mismatch(web_case, monkeypatch):
    from app.models import Branch, BranchComplianceProfile, EmployeeComplianceProfile, CalculationRecord
    client,db,_,company,employee,_=web_case
    company.ips_employer_number="0999-01-99999"
    employee.admission_date=date(2020,1,1)
    employee.base_salary=3044000
    employee.payment_frequency="Mensual"
    employee.ips_contributor=True
    branch=Branch(company_id=company.id,name="Sucursal de prueba")
    db.add(branch)
    db.flush()
    db.add(BranchComplianceProfile(branch_id=branch.id,ips_employer_number="101-1-1"))
    db.add(EmployeeComplianceProfile(employee_id=employee.id,salary_type="Mensual",
        shift="Diurno",daily_hours=8,weekly_hours=48))
    employee.branch_id=branch.id
    db.commit()
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,15))
    url="/app/compliance/portal-reconciliation/importar-pdf"
    headers={"X-CSRF-Token":token(client,url),"Accept":"application/json"}
    def send(header=HEADER):
        return client.post(url,files={"upload":("planilla.pdf",pdf(header+ROWS),"application/pdf")},headers=headers)
    response=send()
    assert response.status_code==200,response.text
    assert response.json()["ready"]==1,response.text
    mismatch=send(HEADER.replace("0101-01-00001","0101-02-00001"))
    assert mismatch.status_code==422
    assert "El RUC coincide" in mismatch.json()["detail"]
    assert "0101-02-00001" in mismatch.json()["detail"]
    assert "101-1-1" in mismatch.json()["detail"]
    employee.branch_id=None
    db.commit()
    other=send()
    assert other.status_code==200
    assert other.json()["ready"]==0
    assert "otra patronal IPS" in other.json()["rows"][0]["issues"][0]
    assert not list(db.scalars(select(CalculationRecord)))
