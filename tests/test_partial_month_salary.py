from datetime import date
import pytest

from app.employment_period_service import periods_for_employee, validate_professional_period
from app.partial_month_salary import verify_partial_salary
from tests.test_labor_suite import web_case
from tests.test_employment_period_service import closed_worker, proposal


def test_partial_salary_requires_dates_and_documented_days(web_case):
    db,company,worker,_,settlement=closed_worker(web_case)
    proposal(db,company,worker,new_admission=date(2026,2,15))
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.status="Vigente"
    new.seniority_from=new.admission_date
    worker.admission_date=new.admission_date
    worker.status="Activo"
    worker.termination_date=None
    db.commit()
    data=dict(kind="salary",month="2026-02",pay_basis="monthly",
        period_start="2026-02-15",period_end="2026-02-28",
        days_paid="14",days_worked="12",partial_link_reviewed="on",
        partial_link_evidence="Asistencia y recibo del período verificados")
    assert validate_professional_period(db,worker,data).id==new.id
    result=verify_partial_salary(new,date(2026,2,1),date(2026,2,28),data)
    assert result["calendar_days"]==14 and result["days_paid"]==14
    for changes in ({"period_start":"2026-02-01"},{"days_paid":"30"},
                    {"days_worked":"15"},{"partial_link_reviewed":""},
                    {"partial_link_evidence":""},{"days_paid":"NaN"}):
        with pytest.raises(ValueError):
            validate_professional_period(db,worker,data|changes)
    assert validate_professional_period(db,worker,{"kind":"salary","month":"2026-03"}).id==new.id
    assert settlement.approved_amount==900000 and old.status=="Cerrado"


def test_partial_payroll_close_requires_approved_matching_evidence(web_case):
    import json
    from app.models import CalculationRecord, Payroll, PayrollLine, PayrollComplianceDetail
    from app.payroll_review import review_payroll
    from tests.test_labor_suite import token
    client,*_=web_case
    db,company,worker,_,settlement=closed_worker(web_case)
    proposal(db,company,worker,new_admission=date(2026,2,15))
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.status="Vigente"
    new.seniority_from=new.admission_date
    worker.admission_date=new.admission_date
    worker.status="Activo"
    worker.termination_date=None
    db.commit()
    payroll=Payroll(company_id=company.id,period="2026-02",status="Borrador")
    db.add(payroll)
    db.flush()
    line=PayrollLine(payroll_id=payroll.id,employee_id=worker.id,base_salary=1866666,
        gross=1866666,ips_employee=168000,ips_base=1866666,ips_rate=9,
        total_discounts=168000,net=1698666)
    db.add(line)
    db.flush()
    detail=PayrollComplianceDetail(payroll_line_id=line.id,period_start=date(2026,2,15),
        period_end=date(2026,2,28),days_worked=12,hours_worked=96,employer_ips=308000)
    db.add(detail)
    db.commit()
    inputs=dict(kind="salary",month="2026-02",pay_basis="monthly",
        apply_ips="on",ips_rate="9",ips_base="1866666",hours_worked="96",
        employment_period_id=str(new.id),period_start="2026-02-15",period_end="2026-02-28",
        days_paid="14",days_worked="12",partial_link_reviewed="on",
        partial_link_evidence="Asistencia y recibo del período verificados")
    evidence=verify_partial_salary(new,date(2026,2,1),date(2026,2,28),inputs)
    output=dict(kind="salary",employment_period_id=new.id,partial_link_provenance=evidence,
        gross=line.gross,discounts=line.total_discounts,net=line.net,employer_contribution=308000,
        earnings=[{"label":"Salario del período","amount":1866666}],
        deductions=[{"label":"Aporte IPS del trabajador","amount":168000}])
    path=f"/app/payrolls/{payroll.id}"
    csrf=token(client,path)
    url=path+"/status"
    form=dict(csrf_token=csrf,status="Cerrada")
    assert client.post(url,data=form,follow_redirects=False).status_code==409
    item=CalculationRecord(company_id=company.id,employee_id=worker.id,source="Centro laboral",
        calculation_type="suite_salary",reference_period="2026-02",status="Aprobado",
        amount=line.net,input_json=json.dumps(inputs),result_json=json.dumps(output))
    db.add(item)
    db.commit()
    assert not review_payroll(db,payroll,[line],{line.id:detail})["conflicts"]
    detail.days_worked=13
    db.commit()
    assert client.post(url,data=form,follow_redirects=False).status_code==409
    detail.days_worked=12
    db.commit()
    # Same gross, discounts and net must not hide a changed taxable base,
    # a reclassified discount, or different attendance / employer contribution.
    for obj, field, value in ((line,"ips_base",1800000),
                              (line,"ips_rate",8),
                              (line,"ips_employee",160000),
                              (line,"other_discount",8000),
                              (detail,"hours_worked",95),
                              (detail,"employer_ips",300000),
                              (detail,"family_allowance",10000)):
        original=getattr(obj,field)
        setattr(obj,field,value)
        db.commit()
        assert client.post(url,data=form,follow_redirects=False).status_code==409
        setattr(obj,field,original)
        db.commit()
    response=client.post(url,data=form,follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    assert payroll.status=="Cerrada" and line.net==1698666
    assert old.status=="Cerrado" and settlement.approved_amount==900000


def test_partial_receipt_becomes_payroll_without_recalculating(web_case):
    import json
    from sqlalchemy import select
    from app.models import CalculationRecord, Payroll, PayrollLine, PayrollComplianceDetail
    from app.rehire_activation import activate_verified_rehire
    from app.partial_month_salary import approved_partial_payroll_values
    from tests.test_labor_suite import token
    client,*_=web_case
    db,company,worker,_,settlement=closed_worker(web_case)
    company.mtess_employer_number="654321"
    company.ips_employer_number="123456"
    worker.ips_contributor=True
    worker.branch_id=None
    db.commit()
    new=proposal(db,company,worker,new_admission=date(2026,2,15))
    new.seniority_from=new.admission_date
    db.commit()
    activate_verified_rehire(db,employee_id=worker.id,allowed_company_ids=[company.id],
        period_id=new.id,today=date(2026,12,2),actor="qa@example.invalid",
        expected_admission=worker.admission_date,expected_termination=worker.termination_date,
        reason="Nuevo contrato y asistencia verificados")
    db.commit()
    first,last=date(2026,2,1),date(2026,2,28)
    inputs=dict(kind="salary",month="2026-02",pay_basis="monthly",salary="4000000",
        apply_ips="on",ips_rate="9",employer_rate="16.5",ips_base="1866666",
        employment_period_id=str(new.id),period_start="2026-02-15",period_end="2026-02-28",
        days_paid="14",days_worked="12",hours_worked="96",payment_method="Transferencia",
        partial_link_reviewed="on",partial_link_evidence="Asistencia y recibo del período verificados")
    evidence=verify_partial_salary(new,first,last,inputs)
    output=dict(kind="salary",employment_period_id=new.id,partial_link_provenance=evidence,
        gross=1866666,discounts=168000,net=1698666,employer_contribution=308000,
        earnings=[{"label":"Salario del período","amount":1866666}],
        deductions=[{"label":"Aporte IPS del trabajador","amount":168000}])
    path="/app/payrolls"
    data=dict(csrf_token=token(client,path),company_id=str(company.id),period="2026-02")
    assert client.post(path,data=data,follow_redirects=False).status_code==409
    item=CalculationRecord(company_id=company.id,employee_id=worker.id,source="Centro laboral",
        calculation_type="suite_salary",reference_period="2026-02",status="Aprobado",
        amount=output["net"],input_json=json.dumps(inputs),result_json=json.dumps(output))
    db.add(item)
    db.commit()
    values,details=approved_partial_payroll_values(new,worker,first,last,item)
    assert values["gross"]==1866666 and details["days_worked"]==12
    response=client.post(path,data=data,follow_redirects=False)
    assert response.status_code==303,response.text
    payroll=db.scalar(select(Payroll).where(Payroll.company_id==company.id,Payroll.period=="2026-02"))
    line=db.scalar(select(PayrollLine).where(PayrollLine.payroll_id==payroll.id,PayrollLine.employee_id==worker.id))
    detail=db.scalar(select(PayrollComplianceDetail).where(PayrollComplianceDetail.payroll_line_id==line.id))
    assert line.gross==1866666 and line.net==1698666 and line.ips_employee==168000
    assert detail.days_worked==12 and detail.period_start==date(2026,2,15)
    assert json.loads(item.result_json)==output and settlement.approved_amount==900000


def test_partial_evidence_accepts_numeric_zero_but_rejects_missing_or_boolean_days():
    from types import SimpleNamespace
    period = SimpleNamespace(id=1, admission_date=date(2026,2,15), termination_date=None)
    first,last=date(2026,2,1),date(2026,2,28)
    data=dict(period_start="2026-02-15",period_end="2026-02-28",pay_basis="monthly",
              days_paid=0,days_worked=0,partial_link_reviewed="on",
              partial_link_evidence="Ausencias verificadas documentalmente")
    evidence=verify_partial_salary(period,first,last,data)
    assert evidence["days_paid"]==evidence["days_worked"]==0
    for field in ("days_paid","days_worked"):
        for value in (None,"",False,True,"NaN"):
            with pytest.raises(ValueError):
                verify_partial_salary(period,first,last,data|{field:value})


def test_november_second_month_defaults(web_case, monkeypatch):
    monkeypatch.setattr("app.salary_month_defaults.current_date", lambda: date(2026,12,11))
    from app.salary_month_defaults import salary_month_defaults
    from app.models import EmployeeComplianceProfile
    db, company, worker, _, settlement = closed_worker(web_case)
    proposal(db,company,worker,new_admission=date(2026,11,2))
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.status="Vigente"
    worker.status="Activo"
    worker.admission_date=new.admission_date
    worker.termination_date=None
    worker.payment_frequency="Mensual"
    profile=db.query(EmployeeComplianceProfile).filter_by(employee_id=worker.id).one_or_none()
    if not profile:
        profile=EmployeeComplianceProfile(employee_id=worker.id)
        db.add(profile)
    profile.shift="Diurno"
    profile.salary_type="Mensual"
    profile.daily_hours=8
    profile.weekly_hours=48
    profile.work_schedule="Mañana: 07:00–12:00 · Tarde: 13:00–16:00 · Noche: :–: · Complementario: :–:"
    db.commit()
    v=salary_month_defaults(db,worker,"2026-11")
    assert (v["period_start"],v["period_end"],v["days_paid"])==("2026-11-02","2026-11-30","29")
    assert (v["expected_days"],v["expected_hours"])==(25,200)
    assert v["partial"] and v["seniority_pending"]
    assert "02/11/2026 al 30/11/2026" in v["partial_link_evidence"]
    assert "29 días remunerados" in v["partial_link_evidence"]
    assert "Asistencia real y ajustes sujetos a revisión" in v["partial_link_evidence"]
    assert "partial_link_evidence" not in salary_month_defaults(db,worker,"2026-12")
    from bs4 import BeautifulSoup
    client,*_=web_case
    page=client.get("/app/liquidaciones",params={"tipo":"salary","company_id":company.id,"employee_id":worker.id,"month":"2026-11"})
    assert page.status_code==200
    soup=BeautifulSoup(page.text,"html.parser")
    assert soup.select_one('[name="partial_link_evidence"]').text==v["partial_link_evidence"]
    assert not soup.select_one('[name="partial_link_reviewed"]').has_attr("checked")
    assert soup.select_one('[name="days_worked"]')["value"]=="25"
    assert soup.select_one('[name="hours_worked"]')["value"]=="200"
    assert soup.select_one('[name="forecast_prefilled"]')["value"]=="on"
    assert soup.select_one('[name="forecast_reviewed"]') is None
    full=client.get("/app/liquidaciones",params={"tipo":"salary","company_id":company.id,"employee_id":worker.id,"month":"2026-12"})
    assert full.status_code==200
    full_soup=BeautifulSoup(full.text,"html.parser")
    assert full_soup.select_one('[data-partial-review]').has_attr("hidden")
    assert full_soup.select_one('[name="days_worked"]')["value"]=="24"
    assert full_soup.select_one('[name="hours_worked"]')["value"]=="192"
    assert full_soup.select_one('[name="forecast_prefilled"]')["value"]=="on"
    assert full_soup.select_one('[name="forecast_reviewed"]') is None
    api=client.get("/api/liquidaciones/asistencia-salarial",params={"company_id":company.id,"employee_id":worker.id,"period":"2026-11"})
    assert api.status_code==200
    assert api.json()["month_suggestion"]["partial_link_evidence"]==v["partial_link_evidence"]
    assert settlement.approved_amount==900000


def test_completed_full_month_saves_prefill_without_extra_checkbox(web_case, monkeypatch):
    import json
    from bs4 import BeautifulSoup
    from app.models import CalculationRecord, EmployeeComplianceProfile
    from tests.test_labor_suite import salary, token
    client, db, _, company, worker, _ = web_case
    monkeypatch.setattr("app.salary_month_defaults.current_date", lambda: date(2026,12,11))
    worker.admission_date = date(2026,8,14)
    worker.payment_frequency = "Mensual"
    profile = db.query(EmployeeComplianceProfile).filter_by(employee_id=worker.id).one_or_none()
    if not profile:
        profile = EmployeeComplianceProfile(employee_id=worker.id)
        db.add(profile)
    profile.shift = "Diurno"
    profile.salary_type = "Mensual"
    profile.daily_hours = 8
    profile.weekly_hours = 48
    db.commit()
    params={"tipo":"salary","company_id":company.id,"employee_id":worker.id,"month":"2026-11"}
    page=client.get("/app/liquidaciones",params=params)
    assert page.status_code==200
    soup=BeautifulSoup(page.text,"html.parser")
    assert soup.select_one('[name="days_worked"]')["value"]=="25"
    assert soup.select_one('[name="hours_worked"]')["value"]=="200"
    assert soup.select_one('[name="forecast_reviewed"]') is None
    assert soup.select_one('[data-partial-review]').has_attr("hidden")
    data=salary(csrf_token=token(client),company_id=str(company.id),employee_id=str(worker.id),
        month="2026-11",days_worked="25",hours_worked="200",period_start="2026-11-01",
        period_end="2026-11-30",forecast_prefilled="on")
    invalid=client.post("/app/liquidaciones/guardar",data=data|{"salary":"0"},follow_redirects=False)
    assert invalid.status_code==422
    assert BeautifulSoup(invalid.text,"html.parser").select_one('[data-partial-review]').has_attr("hidden")
    saved=client.post("/app/liquidaciones/guardar",data=data,follow_redirects=False)
    assert saved.status_code==303,saved.text
    db.expire_all()
    item=db.query(CalculationRecord).filter_by(employee_id=worker.id,reference_period="2026-11").one()
    assert item.status=="Borrador"
    assert json.loads(item.input_json)["hours_worked"]=="200"
    assert json.loads(item.input_json)["forecast_prefilled"]=="on"
