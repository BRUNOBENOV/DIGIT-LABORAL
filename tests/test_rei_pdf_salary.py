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
    assert saved.json()["created_by_document"]=={preview["rows"][0]["document"]:records[0].id}
    # The remaining row must still be actionable after a partial batch is saved.
    refreshed=send().json()
    assert refreshed["ready"]==0
    assert refreshed["fingerprint"]!=preview["fingerprint"]
    assert refreshed["rows"][1]["legajo_action"]=="create"
    comparison=refreshed["rows"][0]["existing_comparison"]
    assert comparison["state"]=="same"
    assert comparison["record_id"]==records[0].id
    assert not comparison["differences"]
    assert refreshed["created_by_document"]=={}
    assert send(confirm="yes",fingerprint=preview["fingerprint"]).status_code==409
    assert len(list(db.scalars(select(CalculationRecord))))==1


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


def test_rei_reuses_registered_reposos_before_salary_approval(web_case, monkeypatch):
    import json
    from app.models import EmployeeComplianceProfile, CalculationRecord, LaborOperation
    from app.salary_month_defaults import salary_month_defaults
    client, db, _, company, worker, _ = web_case
    company.ips_employer_number = "0101-01-00001"
    worker.admission_date = date(2020,1,1)
    worker.base_salary = 3044000
    worker.payment_frequency = "Mensual"
    worker.ips_contributor = True
    db.add(EmployeeComplianceProfile(employee_id=worker.id, salary_type="Mensual",
        shift="Diurno", daily_hours=8, weekly_hours=48))
    for start, end in ((date(2026,10,28),date(2026,11,6)),(date(2026,11,10),date(2026,11,29))):
        db.add(LaborOperation(company_id=company.id, employee_id=worker.id,
            operation_type="reposo", title="Reposo de prueba", effective_date=start,
            end_date=end, status="Registrado",
            payload_json=json.dumps({"subtype":"Reposo","pay_treatment":"ips"})))
    db.commit()
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,15))
    raw=pdf(HEADER+"123456 1000001 PERSONA SINTETICA 405.866 4 405.866 REPOSO\n"
        +"123457 1000002 OTRO EJEMPLO 3.044.000 30 3.044.000 NORMAL\n")
    url="/app/compliance/portal-reconciliation/importar-pdf"
    headers={"X-CSRF-Token":token(client,url),"Accept":"application/json"}
    def post(**data):
        return client.post(url,files={"upload":("planilla.pdf",raw,"application/pdf")},headers=headers,data=data)
    def send():
        response=post()
        assert response.status_code==200,response.text
        return response.json()
    proposal=salary_month_defaults(db,worker,"2026-11")
    assert (proposal["expected_days"],proposal["expected_hours"])==(3,24)
    preview=send()
    row=preview["rows"][0]
    assert row["reposo_days"]==26
    assert (row["expected_days"],row["expected_hours"])==(3,24)
    assert row["preview_net"]==369338
    assert row["net"]==369338 and preview["ready"]==1
    assert "Reposos coinciden con REI" in row["review_notes"][0]
    assert row["reposo_batch_eligible"] is False
    assert not list(db.scalars(select(CalculationRecord)))
    ops=list(db.scalars(select(LaborOperation).where(LaborOperation.operation_type=="reposo")))
    for op in ops:
        op.status="Aprobado"
    db.commit()
    preview=send()
    row=preview["rows"][0]
    assert preview["ready"]==1,preview
    assert row["net"]==369338 and not row["issues"]
    assert "26 días de reposo y 4 días IPS" in row["review_notes"][0]
    assert not list(db.scalars(select(CalculationRecord)))
    # An overlapping interval with the same union of dates cannot be used.
    extra=LaborOperation(company_id=company.id,employee_id=worker.id,
        operation_type="reposo",title="Reposo superpuesto",effective_date=date(2026,11,12),
        end_date=date(2026,11,13),status="Aprobado",
        payload_json=json.dumps({"subtype":"Reposo","pay_treatment":"ips"}))
    db.add(extra)
    db.commit()
    preview=send()
    assert preview["ready"]==0 and preview["rows"][0]["issues"]
    db.delete(extra)
    db.commit()
    preview=send()
    assert len(preview["rows"][0]["reposo_candidates"])==2
    assert preview["rows"][0]["reposo_batch_eligible"] is True
    # One click saves the verified monthly declaration without rewriting the
    # original medical intervals, including the October portion.
    batch=post(confirm="yes",fingerprint=preview["fingerprint"],reposo_batch_confirm="yes")
    assert batch.status_code==200,batch.text
    assert batch.json()["rows"][0]["reposo_reconciled"] is True
    record=db.get(CalculationRecord,batch.json()["created"][0])
    saved=json.loads(record.result_json)
    inputs=json.loads(record.input_json)
    assert record.status=="Borrador" and record.amount==369338
    assert not saved.get("rei_pdf_review_pending")
    assert saved["rei_pdf_evidence"]["reconciliation"]=="reposo_rei_period"
    assert saved["rei_pdf_evidence"]["confirmed_period"]=="2026-11"
    assert all(json.loads(op.payload_json)["pay_treatment"]=="ips" for op in ops)
    assert {op.effective_date for op in ops}=={date(2026,10,28),date(2026,11,10)}
    from app.salary_reconciliation import validate_exception
    from app.salary_novelties import salary_novelties
    nov=salary_novelties(db,company.id,worker.id,"2026-11")
    validate_exception(db,worker,inputs,saved,nov)
    import pytest
    with pytest.raises(ValueError):
        validate_exception(db,worker,inputs,saved,dict(nov,fingerprint="changed"))
    db.delete(record)
    db.commit()
    preview=send()
    fields={"reposo_document":preview["rows"][0]["document"],
        "reposo_reference":"Respaldo de prueba", "reposo_confirm":"yes"}
    assert post(fingerprint="incorrect",**fields).status_code==409
    assert post(fingerprint=preview["fingerprint"],**{**fields,"reposo_confirm":""}).status_code==422
    assert all(json.loads(op.payload_json)["pay_treatment"]=="ips" for op in ops)
    response=post(fingerprint=preview["fingerprint"],**fields)
    assert response.status_code==200,response.text
    assert response.json()["reposo_saved"] is True
    db.expire_all()
    assert all(json.loads(op.payload_json)["pay_treatment"]=="unpaid" for op in ops)
    assert all(json.loads(op.payload_json)["rei_status"]=="Pendiente de verificar" for op in ops)
    preview=send()
    assert not preview["rows"][0].get("reposo_candidates")
    assert preview["ready"]==1,preview
    assert preview["rows"][0]["net"]==369338
    assert len(ops)==2


def test_rei_missing_profile_does_not_hide_known_monthly_calendar(web_case,monkeypatch):
    client, db, _, company, worker, _ = web_case
    company.ips_employer_number="0101-01-00001"
    worker.admission_date=date(2020,1,1)
    worker.base_salary=3044000
    worker.payment_frequency="Mensual"
    worker.ips_contributor=True
    db.commit()
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,15))
    url="/app/compliance/portal-reconciliation/importar-pdf"
    headers={"X-CSRF-Token":token(client,url),"Accept":"application/json"}
    response=client.post(url,files={"upload":("planilla.pdf",pdf(HEADER+ROWS),"application/pdf")},headers=headers)
    assert response.status_code==200,response.text
    row=response.json()["rows"][0]
    assert (row["expected_days"],row["expected_hours"])==(25,200)
    assert row["schedule_reference"]
    assert row["preview_net"]==2770040


def test_unknown_monthly_mode_can_save_exact_draft_but_not_approve(web_case,monkeypatch):
    import json
    from fastapi import HTTPException
    from app.main import _revalidate_calculation_before_approval
    from app.models import CalculationRecord
    client,db,_,company,worker,_=web_case
    company.ips_employer_number="0101-01-00001"
    worker.admission_date=date(2020,1,1)
    worker.base_salary=3044000
    worker.payment_frequency="No especificado"
    worker.ips_contributor=True
    db.commit()
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,15))
    url="/app/compliance/portal-reconciliation/importar-pdf"
    headers={"X-CSRF-Token":token(client,url),"Accept":"application/json"}
    raw=pdf(HEADER+ROWS)
    def send(**data):
        return client.post(url,files={"upload":("planilla.pdf",raw,"application/pdf")},
            data=data,headers=headers)
    preview=send().json()
    assert preview["ready"]==1,preview
    assert preview["rows"][0]["net"]==2770040
    assert preview["rows"][0]["review_notes"]
    saved=send(confirm="yes",fingerprint=preview["fingerprint"])
    assert saved.status_code==200,saved.text
    record=db.scalar(select(CalculationRecord))
    assert record.status=="Borrador"
    assert json.loads(record.result_json)["rei_pdf_review_pending"]["monthly_proposed"]
    assert worker.payment_frequency=="No especificado"
    with pytest.raises(HTTPException,match="modalidad mensual"):
        _revalidate_calculation_before_approval(record,db)
    worker.payment_frequency="Jornal"
    db.commit()
    # Existing drafts are still protected; the importer never changes a known modality.
    with pytest.raises(HTTPException,match="modalidad mensual"):
        _revalidate_calculation_before_approval(record,db)


def test_rei_create_legajo_and_refresh_without_second_pdf_selection(web_case,monkeypatch):
    from app.models import Employee, EmployeeComplianceProfile, CalculationRecord
    client,db,_,company,worker,_=web_case
    company.ips_employer_number="0101-01-00001"
    worker.admission_date=date(2020,1,1)
    worker.base_salary=3044000
    worker.payment_frequency="Mensual"
    worker.ips_contributor=True
    db.commit()
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,15))
    raw=pdf(HEADER+ROWS)
    url="/app/compliance/portal-reconciliation/importar-pdf"
    headers={"X-CSRF-Token":token(client,url),"Accept":"application/json"}
    def send(**data):
        return client.post(url,files={"upload":("planilla.pdf",raw,"application/pdf")},data=data,headers=headers)
    before=send().json()
    row=before["rows"][1]
    assert row["legajo_action"]=="create"
    assert row["legajo_fields"]["base_salary"]==""  # Reposo amount is not the contractual salary.
    fields=dict(full_name=row["name"],position="Auxiliar",admission_date="2025-01-01",
        base_salary="3044000",contract_type="Tiempo indefinido",payment_frequency="Mensual",
        shift="Diurno",daily_hours="8",weekly_hours="48")
    args=dict(legajo_document=row["document"],legajo_data=__import__("json").dumps(fields))
    assert send(fingerprint="stale",**args).status_code==409
    response=send(fingerprint=before["fingerprint"],**args)
    assert response.status_code==200,response.text
    after=response.json()
    created=db.get(Employee,after["legajo_saved"])
    assert created.company_id==company.id and created.document_number=="1000002"
    assert created.base_salary==3044000 and created.ips_contributor
    assert after["rows"][1]["employee_id"]==created.id
    assert after["rows"][1]["legajo_action"] is None
    assert db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id==created.id)).weekly_hours==48
    assert send(fingerprint=before["fingerprint"],**args).status_code==409
    assert not list(db.scalars(select(CalculationRecord)))


def test_rei_complete_only_missing_profile_fields(web_case,monkeypatch):
    import json
    from app.models import EmployeeComplianceProfile
    client,db,_,company,worker,_=web_case
    company.ips_employer_number="0101-01-00001"
    worker.admission_date=date(2020,1,1)
    worker.base_salary=3044000
    worker.payment_frequency="No especificado"
    worker.ips_contributor=True
    db.add(EmployeeComplianceProfile(employee_id=worker.id,salary_type="No especificado",
        shift="Diurno",daily_hours=8,weekly_hours=48))
    db.commit()
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,15))
    url="/app/compliance/portal-reconciliation/importar-pdf"
    headers={"X-CSRF-Token":token(client,url),"Accept":"application/json"}
    raw=pdf(HEADER+ROWS)
    def send(**data):
        return client.post(url,files={"upload":("planilla.pdf",raw,"application/pdf")},data=data,headers=headers)
    before=send().json()
    assert before["rows"][0]["legajo_action"]=="complete"
    assert set(before["rows"][0]["legajo_fields"])=={"payment_frequency"}
    args=dict(fingerprint=before["fingerprint"],legajo_document="1000001")
    fields={"payment_frequency":"Mensual"}
    assert send(**args,legajo_data=json.dumps(dict(fields,daily_hours="4"))).status_code==409
    response=send(**args,legajo_data=json.dumps(fields))
    assert response.status_code==200,response.text
    assert response.json()["rows"][0]["net"]==2770040
    assert response.json()["rows"][0]["legajo_action"] is None
    db.refresh(worker)
    assert worker.payment_frequency=="Mensual" and worker.base_salary==3044000
    profile=db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id==worker.id))
    assert profile.daily_hours==8 and profile.salary_type=="Mensual"


def test_rei_comparison_distinguishes_changed_declarations_from_unverified_origin():
    from types import SimpleNamespace
    import json
    from app.portal_reconciliation_routes import _rei_existing_comparison
    plan={"period":"2026-11","patronal":"0101-01-00001"}
    incoming={"document":"1000001","days_ips":4,"salary_real_ips":405866,
              "salary_paid_ips":405866,"movement":"REPOSO"}
    proof={"period":"2026-11","patronal":"0101-01-00001","plan_id":"123",
           "sha256":"a"*64,"days_ips":30,"real":3044000,"imponible":3044000,
           "movement":"NORMAL"}
    record=SimpleNamespace(id=42,status="Aprobado",result_json=json.dumps({"rei_pdf_evidence":proof}))
    result=_rei_existing_comparison(record,plan,incoming)
    assert result["state"]=="changed"
    assert len(result["differences"])==4
    assert result["differences"][0]=={"field":"Días IPS","before":30,"after":4}
    assert result["record_id"]==42
    proof["patronal"]="0202-01-00001"
    record.result_json=json.dumps({"rei_pdf_evidence":proof})
    assert _rei_existing_comparison(record,plan,incoming)["state"]=="unverified"
    record.result_json="{}"
    assert _rei_existing_comparison(record,plan,incoming)["state"]=="unverified"


def test_rei_replaces_only_an_unlinked_draft_and_preserves_original(web_case,monkeypatch):
    import json
    from app.models import EmployeeComplianceProfile, CalculationRecord, LaborOperation
    client,db,_,company,worker,_=web_case
    company.ips_employer_number="0101-01-00001"
    worker.admission_date=date(2020,1,1)
    worker.base_salary=3044000
    worker.payment_frequency="Mensual"
    worker.ips_contributor=True
    db.add(EmployeeComplianceProfile(employee_id=worker.id,salary_type="Mensual",
        shift="Diurno",daily_hours=8,weekly_hours=48))
    db.commit()
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,15))
    url="/app/compliance/portal-reconciliation/importar-pdf"
    csrf=token(client,url)
    def send(raw,**data):
        return client.post(url,files={"upload":("planilla.pdf",raw,"application/pdf")},
                           data={"csrf_token":csrf,**data},headers={"X-CSRF-Token":csrf})
    original=pdf(HEADER+ROWS)
    preview=send(original).json()
    created=send(original,confirm="yes",fingerprint=preview["fingerprint"])
    assert created.status_code==200,created.text
    origin=db.get(CalculationRecord,created.json()["created"][0])
    before=(origin.input_json,origin.result_json,origin.amount)
    db.add(LaborOperation(company_id=company.id,employee_id=worker.id,
        operation_type="reposo",title="Reposo sintético",effective_date=date(2026,11,1),
        end_date=date(2026,11,26),status="Aprobado",
        payload_json=json.dumps({"subtype":"Reposo","pay_treatment":"unpaid","reason":"Respaldo sintético"})))
    db.commit()
    corrected=pdf(HEADER.replace("3.449.866","811.732").replace("12345","12346")+
                  ROWS.replace("3.044.000 30 3.044.000 NORMAL","405.866 4 405.866 REPOSO"))
    response=send(corrected)
    assert response.status_code==200,response.text
    preview=response.json()
    assert preview["rows"][0]["replace_draft_id"]==origin.id,preview
    assert preview["ready"]==1
    assert send(corrected,confirm="yes",fingerprint="stale").status_code==409
    assert origin.status=="Borrador"
    result=send(corrected,confirm="yes",fingerprint=preview["fingerprint"])
    assert result.status_code==200,result.text
    db.expire_all()
    replacement=db.get(CalculationRecord,result.json()["created"][0])
    assert origin.status=="Rectificado"
    assert (origin.input_json,origin.result_json,origin.amount)==before
    assert replacement.status=="Borrador" and replacement.amount==369338
    assert json.loads(replacement.result_json)["rei_draft_replacement"]["record_id"]==origin.id
    again=send(corrected).json()
    assert again["ready"]==0 and again["rows"][0]["existing_comparison"]["state"]=="same"
    assert len(list(db.scalars(select(CalculationRecord))))==2
