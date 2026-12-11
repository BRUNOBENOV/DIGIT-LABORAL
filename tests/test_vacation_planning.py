from datetime import date

from app.vacation_planning import calendar_range


def test_vacation_dates_cross_year_and_exclude_holidays():
    # Christmas and New Year's Day, Sundays excluded on six-day reference.
    result = calendar_range(date(2026,12,21), quantity=12)
    assert result == {"days":12,"end":"2027-01-05","start_valid":True}
    result = calendar_range(date(2026,12,23), date(2027,1,8))
    assert result["days"] == 13
    assert result["start_valid"] is False


def test_monday_holiday_start():
    assert calendar_range(date(2026,12,9),quantity=6)["start_valid"]
    assert not calendar_range(date(2026,12,8),quantity=6)["start_valid"]


from tests.test_labor_suite import token, web_case


def test_vacation_proposal_and_linked_reop_draft(web_case):
    import json
    from app.models import ComplianceEvent
    client, db, _, company, worker, other = web_case
    worker.admission_date=date(2025,7,1)
    worker.payment_frequency="Mensual"
    worker.base_salary=3044000
    db.commit()
    params={"employee_id":worker.id,"period_year":2026,"start_date":"2026-12-21","quantity":12}
    result=client.get("/api/vacations/proposal",params=params)
    assert result.status_code==200,result.text
    p=result.json()
    assert (p["days"],p["end"])==(12,"2027-01-05")
    assert p["amount"]==1217600
    assert client.get("/api/vacations/proposal",params=params|{"employee_id":other.id}).status_code==404
    response=client.post("/app/vacations",data={
        "csrf_token":token(client),"employee_id":str(worker.id),"period_year":"2026",
        "entitled_days":"12","used_days":"0","start_date":"2026-12-21","end_date":"2027-01-05",
        "status":"Aprobada","applicant":"Empleador","payment_method":"Efectivo",
        "notice_date":"2026-11-27","notes":"Vacaciones programadas"
    },follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    event=db.query(ComplianceEvent).filter_by(employee_id=worker.id,authority="REOP",event_type="Vacaciones").one()
    data=json.loads(event.payload_json)
    assert data["planned_days"]==12 and data["proposed_amount"]==1217600
    assert data["paid_amount"] is None and data["payment_date"]==""
    assert data["proposed_factor"]==1 and data["proposed_daily_base"]=="101466.67"
    assert data["applicant"]=="Empleador" and data["notice_date"]=="2026-11-27"
    assert event.status=="Borrador"
    detail=client.get(response.headers["location"])
    assert detail.status_code==200
    assert "Abrir formulario REOP" in detail.text


def test_vacation_entitlement_without_dates_uses_acquired_anniversary(web_case,monkeypatch):
    client,db,_,company,worker,_=web_case
    worker.admission_date=date(2021,2,1)
    db.commit()
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2026,12,11))
    params={"employee_id":worker.id,"period_year":2026}
    response=client.get("/api/vacations/proposal",params=params)
    assert response.status_code==200,response.text
    result=response.json()
    assert result["admission"]=="2021-02-01"
    assert result["acquired"]=="2026-02-01"
    assert result["acquired_years"]==5
    assert result["legal_days"]==12 and result["available"]==12
    assert result["days"] is None and result["amount"] is None
    future=client.get("/api/vacations/proposal",params=params|{"period_year":2027}).json()
    assert future["legal_days"]==0 and future["available"]==0
    monkeypatch.setattr("app.main.current_paraguay_date",lambda:date(2027,2,1))
    future=client.get("/api/vacations/proposal",params=params|{"period_year":2027}).json()
    assert future["acquired_years"]==6 and future["legal_days"]==18
