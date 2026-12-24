from datetime import date
from io import BytesIO
import json

import fitz
from PIL import Image

from app.labor_calculator import calculate
from app.models import CompanyBranding, ComplianceEvent, EmployeeComplianceProfile, Vacation
from app.vacation_payment_offset import allocate, salary_offsets
from tests.test_labor_suite import salary, token, web_case


def test_allocation_crosses_year_without_losing_guaranies():
    amounts=allocate(1217600,date(2026,12,21),date(2027,1,5))
    assert amounts=={"2026-12":913200,"2027-01":304400}
    assert sum(allocate(1217601,date(2026,12,21),date(2027,1,5)).values())==1217601


def test_payment_offset_does_not_change_gross_or_ips():
    regular=calculate(salary(salary="3044000"))
    result=calculate(salary(salary="3044000",vacation_paid_offset="913200"))
    assert result["gross"]==regular["gross"]
    assert result["net"]==regular["net"]-913200
    assert result["employer_contribution"]==regular["employer_contribution"]
    assert any(x["label"]=="Remuneración vacacional ya abonada" and x["amount"]==913200 for x in result["deductions"])


def test_vacation_receipt_and_confirmed_payment_allocation(web_case,monkeypatch):
    client,db,_,company,worker,other=web_case
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,11))
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,12,11))
    worker.admission_date=date(2025,7,1)
    worker.payment_frequency="Mensual"
    worker.base_salary=3044000
    profile=db.query(EmployeeComplianceProfile).filter_by(employee_id=worker.id).one_or_none()
    if not profile:
        profile=EmployeeComplianceProfile(employee_id=worker.id)
        db.add(profile)
    profile.shift="Diurno"
    profile.salary_type="Mensual"
    profile.daily_hours=8
    profile.weekly_hours=48
    profile.work_schedule=""
    image=BytesIO()
    Image.new("RGB",(120,60),"#225588").save(image,format="PNG")
    brand=company.branding
    if not brand:
        brand=CompanyBranding(company_id=company.id)
        db.add(brand)
    brand.logo_bytes=image.getvalue()
    brand.logo_content_type="image/png"
    db.commit()
    response=client.post("/app/vacations",data={"csrf_token":token(client),"employee_id":str(worker.id),"period_year":"2026",
        "entitled_days":"12","used_days":"0","start_date":"2026-12-21","end_date":"2027-01-05",
        "status":"Aprobada","applicant":"Empleador","payment_method":"Efectivo"},follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    item=db.query(Vacation).filter_by(employee_id=worker.id).one()
    assert salary_offsets(db,worker,"2026-12")==[]
    pdf=client.get(f"/app/vacations/{item.id}/recibo.pdf")
    assert pdf.status_code==200
    with fitz.open(stream=pdf.content,filetype="pdf") as doc:
        assert len(doc) == 1
        assert "ORIGINAL" in doc[0].get_text() and "DUPLICADO" in doc[0].get_text()
        assert any(page.get_images() for page in doc)
        assert "No acredita pago" in "".join(page.get_text() for page in doc) or "No acredita pago" in "".join(page.get_text() for page in doc).capitalize()
    paid=client.post(f"/app/vacations/{item.id}/payment",data={"csrf_token":token(client),"paid_amount":"1217600","payment_date":"2026-12-10","payment_allocation":"included"},follow_redirects=False)
    assert paid.status_code==303,paid.text
    db.expire_all()
    assert salary_offsets(db,worker,"2026-12")[0]["amount"]==913200
    assert salary_offsets(db,worker,"2027-01")[0]["amount"]==304400
    event=db.query(ComplianceEvent).filter_by(employee_id=worker.id,event_type="Vacaciones").one()
    assert event.status=="Borrador"
    assert json.loads(event.payload_json)["salary_payment_allocation"]["paid_amount"]==1217600


def test_double_vacation_only_ordinary_portion_and_no_future_payment(web_case,monkeypatch):
    from app.vacation_payment_offset import payment_snapshot
    _,db,_,company,worker,_=web_case
    worker.payment_frequency="Mensual"
    profile=db.query(EmployeeComplianceProfile).filter_by(employee_id=worker.id).one_or_none()
    if not profile:
        profile=EmployeeComplianceProfile(employee_id=worker.id)
        db.add(profile)
    profile.shift="Diurno"
    profile.salary_type="Mensual"
    profile.daily_hours=8
    profile.weekly_hours=48
    profile.work_schedule=""
    item=Vacation(employee_id=worker.id,period_year=2026,entitled_days=12,used_days=0,
        start_date=date(2026,12,21),end_date=date(2027,1,5),status="Aprobada",
        paid_amount=2435200,payment_date=date(2026,12,19))
    db.add(item)
    db.commit()
    monkeypatch.setattr("app.vacation_payment_offset.proposal",lambda *a,**kw:
        {"factor":2,"legal_days":12,"days":12,"amount":2435200})
    import pytest
    with pytest.raises(ValueError):
        payment_snapshot(db,item,{},date(2026,12,12))
    snapshot=payment_snapshot(db,item,{},date(2026,12,19))
    assert snapshot["ordinary_amount"]==1217600
    assert sum(snapshot["allocation"].values())==1217600
    event=ComplianceEvent(company_id=company.id,employee_id=worker.id,authority="REOP",
        event_type="Vacaciones",event_date=item.start_date,status="Borrador",
        source_key=f"vacation:{item.id}:reop",
        payload_json=json.dumps({"salary_payment_allocation":snapshot}))
    db.add(event)
    db.commit()
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,12,12))
    assert salary_offsets(db,worker,"2026-12")==[]
    from app.vacation_payment_offset import planned_salary_offsets
    pending = planned_salary_offsets(db,worker,"2026-12")
    assert pending[0]["amount"] == 913200
    assert pending[0]["factor"] == 2
    assert pending[0]["future_payment"] is True
    assert planned_salary_offsets(db,worker,"2027-01")[0]["amount"] == 304400
    # Removing the explicit reconciliation must never turn the projected
    # amount into a deduction merely because the payment date arrives.
    event.payload_json = "{}"
    db.commit()
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,12,19))
    assert salary_offsets(db,worker,"2026-12") == []
    assert planned_salary_offsets(db,worker,"2026-12")[0]["amount"] == 913200
    event.payload_json = json.dumps({"salary_payment_allocation":snapshot})
    db.commit()
    assert planned_salary_offsets(db,worker,"2026-12",salary_offsets(db,worker,"2026-12")) == []
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,12,19))
    assert salary_offsets(db,worker,"2026-12")[0]["amount"]==913200
    assert salary_offsets(db,worker,"2027-01")[0]["amount"]==304400


def test_live_salary_projection_is_not_an_effective_deduction(monkeypatch):
    from types import SimpleNamespace
    from app.calculator_routes import salary_display_summary
    monkeypatch.setattr("app.salary_data.approved_salary", lambda *a: None)
    monkeypatch.setattr("app.vacation_payment_offset.planned_salary_offsets",
        lambda *a: [{"vacation_id": 1, "amount": 710267}])
    data = salary(salary="3044000", month="2026-12")
    result = calculate(data)
    employee = SimpleNamespace(company_id=1, id=2, ips_contributor=True)
    summary = salary_display_summary(result, data, None, employee)
    assert summary["net"] == result["net"]
    assert summary["net_current"] == 2770040
    assert summary["net_projected"] == 2059773
    assert summary["net_projected_if_ips_withheld"] == 2123697
    assert summary["vacation_planned_offset"] == 710267
    assert "net_projected" not in salary_display_summary(
        result, dict(data, rectifies_record_id="123"), None, employee)


def test_documented_vacation_ips_credit_matches_separate_receipt():
    result = calculate(salary(salary="3044000", month="2026-12",
        vacation_paid_offset="710267", vacation_ips_withheld="63924"))
    assert result["gross"] == 3044000
    assert result["net"] == 2123697
    assert result["vacation_ips_withheld"] == 63924
    assert result["employer_contribution"] == 502260
    assert next(row["amount"] for row in result["deductions"]
                if row["label"] == "Aporte IPS del trabajador") == 210036
    assert calculate(salary(salary="3044000", vacation_paid_offset="710267"))["net"] == 2059773


def test_vacation_withholding_requires_receipt_and_splits_across_months(web_case, monkeypatch):
    from app.vacation_payment_offset import payment_snapshot, ordinary_ips_credit
    import pytest
    _, db, _, company, worker, _ = web_case
    worker.payment_frequency = "Mensual"
    worker.ips_contributor = True
    profile = db.query(EmployeeComplianceProfile).filter_by(employee_id=worker.id).one_or_none()
    if not profile:
        profile = EmployeeComplianceProfile(employee_id=worker.id)
        db.add(profile)
    profile.shift = "Diurno"
    profile.salary_type = "Mensual"
    profile.daily_hours = 8
    profile.weekly_hours = 48
    profile.work_schedule = ""
    item = Vacation(employee_id=worker.id, period_year=2026, entitled_days=12,
        used_days=0, start_date=date(2026,12,21), end_date=date(2027,1,5),
        status="Aprobada", paid_amount=2435200, payment_date=date(2026,12,10))
    db.add(item)
    db.commit()
    monkeypatch.setattr("app.vacation_payment_offset.proposal", lambda *a,**kw:
        {"factor":2,"legal_days":12,"days":12,"amount":2435200})
    with pytest.raises(ValueError):
        payment_snapshot(db,item,{},date(2026,12,12),ordinary_ips_withheld=219168,ips_evidence="Recibo 100")
    with pytest.raises(ValueError):
        payment_snapshot(db,item,{},date(2026,12,12),ordinary_ips_withheld=109584)
    snapshot = payment_snapshot(db,item,{},date(2026,12,12),
        ordinary_ips_withheld=ordinary_ips_credit(1217600),ips_evidence="Recibo 100")
    assert snapshot["ips_allocation"] == {"2026-12":82188,"2027-01":27396}
    db.add(ComplianceEvent(company_id=company.id,employee_id=worker.id,authority="REOP",
        event_type="Vacaciones",event_date=item.start_date,status="Borrador",
        source_key=f"vacation:{item.id}:reop",payload_json=json.dumps({"salary_payment_allocation":snapshot})))
    db.commit()
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,12,12))
    assert salary_offsets(db,worker,"2026-12")[0]["ips_withheld"] == 82188
    assert salary_offsets(db,worker,"2027-01")[0]["ips_withheld"] == 27396


def test_reduced_salary_does_not_project_vacation_twice(monkeypatch):
    from types import SimpleNamespace
    from app.calculator_routes import salary_display_summary
    from app.vacation_payment_offset import salary_proration_state
    monkeypatch.setattr("app.salary_data.approved_salary", lambda *a: None)
    monkeypatch.setattr("app.vacation_payment_offset.planned_salary_offsets",
        lambda *a: [{"vacation_id": 1, "amount": 710267}])
    employee = SimpleNamespace(company_id=1, id=2, ips_contributor=True)
    data = salary(salary="3044000", month="2026-12", days_paid="23",
        monthly_proration_rounding="ips_truncate")
    result = calculate(data)
    summary = salary_display_summary(result, data, None, employee)
    assert summary["values"]["salary"] == 2333733
    assert summary["values"]["ips"] == 210036
    assert summary["net"] == 2123697
    assert "net_projected" not in summary
    assert "sin segundo descuento" in summary["vacation_proration_notice"]
    assert salary_proration_state(data, 710267) == "already_prorated"
    assert salary_proration_state(data, 710267, verified_absence_days=23) == "absence"
    assert salary_proration_state(dict(data, days_paid="22"), 710267) == "review"
    assert salary_proration_state(dict(data, days_paid="30"), 710267) == "full"
    other = dict(data, days_paid="22")
    other_summary = salary_display_summary(calculate(other), other, None, employee)
    assert "net_projected" not in other_summary
    assert "Revisá" in other_summary["vacation_proration_notice"]


def test_suggest_separate_salary_days_from_ordinary_amount():
    from app.vacation_payment_offset import suggested_separate_salary_days
    assert suggested_separate_salary_days(3044000, 710267) == 23
    assert suggested_separate_salary_days(3044000, 1116133) == 19
    assert suggested_separate_salary_days(3044000, 1) is None
    assert suggested_separate_salary_days(3044000, 710000) is None
    assert suggested_separate_salary_days(0, 710267) is None


def test_salary_defaults_prepare_separate_vacation_draft(web_case, monkeypatch):
    from app.salary_month_defaults import salary_month_defaults
    _, db, _, company, worker, _ = web_case
    worker.admission_date = date(2021, 2, 1)
    worker.payment_frequency = "Mensual"
    worker.base_salary = 3044000
    profile = db.query(EmployeeComplianceProfile).filter_by(employee_id=worker.id).one_or_none()
    if not profile:
        profile = EmployeeComplianceProfile(employee_id=worker.id)
        db.add(profile)
    profile.shift = "Diurno"
    profile.salary_type = "Mensual"
    profile.daily_hours = 8
    profile.weekly_hours = 48
    profile.work_schedule = ""
    db.add(Vacation(employee_id=worker.id, period_year=2026, entitled_days=7, used_days=0,
        status="Aprobada", start_date=date(2026,12,21), end_date=date(2026,12,29)))
    db.commit()
    monkeypatch.setattr("app.salary_month_defaults.salary_for_period", lambda *a: (3044000, None))
    monkeypatch.setattr("app.vacation_payment_offset.salary_offsets", lambda *a: [])
    monkeypatch.setattr("app.vacation_payment_offset.planned_salary_offsets",
        lambda *a: [{"vacation_id": 1, "amount": 710267}])
    monkeypatch.setattr("app.salary_data.approved_salary", lambda *a: None)
    monkeypatch.setattr("app.salary_novelties.salary_novelties",
        lambda *a: {"unpaid_days":0,"requires_review":False})
    proposal = salary_month_defaults(db, worker, "2026-12")
    assert proposal["days_paid"] == "23"
    assert proposal["vacation_salary_days"] == 7
    assert proposal["vacation_salary_draft"] is True
    monkeypatch.setattr("app.salary_novelties.salary_novelties",
        lambda *a: {"unpaid_days":1,"requires_review":False})
    assert salary_month_defaults(db, worker, "2026-12")["days_paid"] == "30"
