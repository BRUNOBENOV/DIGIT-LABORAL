import pytest
from app.payroll_calendar import calendar_proposal
from tests.test_labor_suite import web_case


def test_calendar_decrees_and_weekly_distribution():
    p = calendar_proposal("2026-12")
    assert (p["paid"], p["days"], p["hours"], p["sundays"]) == (30, 24, 192, 4)
    assert [day for day, _ in p["holidays"]] == ["2026-12-07", "2026-12-08", "2026-12-25"]
    assert calendar_proposal("2026-12", 8, 44)["hours"] == 176
    assert calendar_proposal("2026-02")["paid"] == 30
    assert calendar_proposal("2026-09")["holidays"][0][0] == "2026-09-28"
    with pytest.raises(ValueError):
        calendar_proposal("2027-01")
    with pytest.raises(ValueError):
        calendar_proposal("2026-12", 9, 54)


def test_calendar_bulk_preserves_salary_and_requires_confirmation(web_case, monkeypatch):
    from datetime import date
    from app import main
    from app.models import Payroll, PayrollLine, PayrollComplianceDetail
    from app.payroll_calendar import proposal_digest, proposals_for_payroll
    from app.payroll_review import review_payroll
    from tests.test_labor_suite import token
    client, db, _, company, employee, _ = web_case
    employee.admission_date = date(2020, 1, 1)
    employee.payment_frequency = "Mensual"
    payroll = Payroll(company_id=company.id, period="2026-11", total_gross=1000000,
                      total_ips_employee=90000, total_net=910000)
    db.add(payroll)
    db.flush()
    line = PayrollLine(payroll_id=payroll.id, employee_id=employee.id, base_salary=1000000,
                       gross=1000000, ips_base=1000000, ips_rate=9, ips_employee=90000,
                       total_discounts=90000, net=910000)
    db.add(line)
    db.commit()
    monkeypatch.setattr(main, "current_paraguay_date", lambda: date(2026, 12, 3))
    path = f"/app/payrolls/{payroll.id}"
    page = client.get(path)
    assert page.status_code == 200, page.text
    assert "Confirmar asistencia y pago en bloque" in page.text
    csrf = token(client, path)
    assert client.post(path + "/status", data={"csrf_token":csrf,"status":"Cerrada","next_step":"reop"}).status_code == 409
    proposals = proposals_for_payroll(db, payroll, [line], {}, review_payroll(db, payroll, [line], {}))
    data = {"csrf_token": csrf, "calendar_digest": proposal_digest(proposals), "payment_method": "3"}
    assert client.post(path + "/confirm-calendar", data=data).status_code == 422
    response = client.post(path + "/confirm-calendar", data=data | {"confirmed": "si"}, follow_redirects=False)
    assert response.status_code == 303, response.text
    db.expire_all()
    detail = db.query(PayrollComplianceDetail).filter_by(payroll_line_id=line.id).one()
    assert detail.days_paid == 30
    assert detail.days_worked == 25 and detail.hours_worked == 200
    assert line.net == 910000 and payroll.total_gross == 1000000
    assert client.post(path + "/confirm-calendar", data=data | {"confirmed": "si"}).status_code == 409
    closed = client.post(path + "/status", data={"csrf_token":csrf,"status":"Cerrada","next_step":"reop"}, follow_redirects=False)
    assert closed.status_code == 303, closed.text
    assert "authority=REOP&source_type=payroll" in closed.headers["location"]


def test_reop_uses_separate_paid_days_without_exceeding_actual_february_days(monkeypatch):
    from datetime import date
    from app.official_salary_import import prepare_import
    from tests.test_official_salary_import import fixture_records
    company, _, _, detail = fixture_records(monkeypatch)
    detail.period_start = date(2026, 2, 1)
    detail.period_end = date(2026, 2, 28)
    detail.days_worked = 24
    detail.days_paid = 30
    detail.hours_worked = 192
    rows, errors = prepare_import(None, company, "2026-02", "REOP", payment_code="auto")
    assert not errors, errors
    assert rows[0][5] == 30 and rows[0][7] == 192


def test_legacy_unknown_profile_autofill_and_known_jornalero_excluded(web_case, monkeypatch):
    from datetime import date
    from app import main
    from app.models import Employee, EmployeeComplianceProfile, Payroll, PayrollLine, PayrollComplianceDetail
    from app.payroll_calendar import proposals_for_payroll, proposal_digest
    from app.payroll_review import review_payroll
    from tests.test_labor_suite import token
    from bs4 import BeautifulSoup
    client, db, _, company, worker, _ = web_case
    worker.admission_date = date(2020,1,1)
    worker.payment_frequency = "No especificado"
    worker.contract_type = "No especificado"
    worker.ips_contributor = True
    other = Employee(company_id=company.id, full_name="Jornalero", document_number="1000003",
                     admission_date=date(2020,1,1), payment_frequency="Jornal", ips_contributor=False)
    db.add(other); db.flush()
    db.add(EmployeeComplianceProfile(employee_id=worker.id,salary_type="No especificado",shift="No especificado",daily_hours=8,weekly_hours=48))
    payroll=Payroll(company_id=company.id,period="2026-11")
    db.add(payroll);db.flush()
    lines=[PayrollLine(payroll_id=payroll.id,employee_id=p.id,base_salary=1000000,gross=1000000,
                       ips_base=1000000 if p.ips_contributor else 0,net=910000 if p.ips_contributor else 1000000)
           for p in (worker,other)]
    db.add_all(lines);db.commit()
    monkeypatch.setattr(main,"current_paraguay_date",lambda:date(2026,12,3))
    path=f"/app/payrolls/{payroll.id}"
    response=client.get(path)
    assert response.status_code==200,response.text
    soup=BeautifulSoup(response.text,"html.parser")
    form=soup.select_one(f'form[action="{path}/lines/{lines[0].id}"]')
    for name,value in {"period_start":"2026-11-01","period_end":"2026-11-30","days_paid":"30","days_worked":"25","hours_worked":"200"}.items():
        assert form.select_one(f'[name="{name}"]')["value"]==value
    assert form.select_one('[name="calendar_line_confirmed"]')
    assert "Modalidad no mensual o contrato parcial." in response.text
    assert db.query(PayrollComplianceDetail).count()==0
    proposals=proposals_for_payroll(db,payroll,lines,{},review_payroll(db,payroll,lines,{}))
    assert list(proposals)==[lines[0].id] and proposals[lines[0].id]["assumed_profile"]
    data={"csrf_token":token(client,path),"calendar_digest":proposal_digest(proposals),"payment_method":"3","confirmed":"si"}
    response=client.post(path+"/confirm-calendar",data=data,follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    assert db.query(PayrollComplianceDetail).count()==1
    assert worker.payment_frequency=="No especificado"
    assert db.query(PayrollComplianceDetail).one().days_paid==30


def test_zero_night_placeholders_are_not_night_work():
    from app.payroll_calendar import has_night_schedule
    assert not has_night_schedule("Mañana: 07:00–12:00 · Tarde: 13:00–16:00 · Noche: 00:00–00:00")
    assert not has_night_schedule("Noche: 0–0 · Complementario: 00:00–00:00")
    assert not has_night_schedule("Noche: —–—")
    assert has_night_schedule("Noche: 22:00–06:00")
    assert has_night_schedule("Mañana: 08:00–12:00 · Noche: 00:00–03:00")


def test_calendar_seven_workers_with_empty_night_slots_and_common_schedule(web_case, monkeypatch):
    from datetime import date
    from app import main
    from app.models import Employee, EmployeeComplianceProfile, Payroll, PayrollLine, PayrollComplianceDetail
    from app.payroll_calendar import proposals_for_payroll, proposal_digest
    from app.payroll_review import review_payroll
    from tests.test_labor_suite import token
    from bs4 import BeautifulSoup
    client, db, _, company, worker, _ = web_case
    worker.admission_date = date(2020,1,1)
    worker.payment_frequency = "No especificado"
    worker.ips_contributor = True
    workers = [worker]
    for i in range(6):
        workers.append(Employee(company_id=company.id, full_name=f"Funcionario {i}",
            document_number=str(2000000+i), admission_date=date(2020,1,1),
            payment_frequency="No especificado", ips_contributor=i==0))
    db.add_all(workers); db.flush()
    for p in workers:
        db.add(EmployeeComplianceProfile(employee_id=p.id, salary_type="No especificado",
            shift="No especificado", work_schedule="Mañana: 07:00–12:00 · Tarde: 13:00–16:00 · Noche: 00:00–00:00",
            daily_hours=8, weekly_hours=48))
    payroll=Payroll(company_id=company.id,period="2026-11")
    db.add(payroll); db.flush()
    lines=[PayrollLine(payroll_id=payroll.id,employee_id=p.id,base_salary=1000000,gross=1000000,
        ips_base=1000000 if p.ips_contributor else 0,net=910000 if p.ips_contributor else 1000000)
        for p in workers]
    db.add_all(lines); db.commit()
    monkeypatch.setattr(main,"current_paraguay_date",lambda:date(2026,12,3))
    path=f"/app/payrolls/{payroll.id}"
    page=client.get(path)
    assert page.status_code==200,page.text
    assert "7 de 7 funcionarios" in page.text
    soup=BeautifulSoup(page.text,"html.parser")
    assert len(soup.select('input[name="hours_worked"][value="200"]'))==7
    page=client.get(path+"?schedule_choice=44")
    soup=BeautifulSoup(page.text,"html.parser")
    assert page.status_code==200,page.text
    assert len(soup.select('input[name="hours_worked"][value="184"]'))==7
    assert len(soup.select('input[name="days_paid"][value="30"]'))==7
    assert db.query(PayrollComplianceDetail).count()==0
    proposals=proposals_for_payroll(db,payroll,lines,{},review_payroll(db,payroll,lines,{}),schedule_choice="44")
    data={"csrf_token":token(client,path),"calendar_digest":proposal_digest(proposals),
          "schedule_choice":"44","payment_method":"3","confirmed":"si"}
    assert client.post(path+"/confirm-calendar",data=data,follow_redirects=False).status_code==303
    db.expire_all()
    assert db.query(PayrollComplianceDetail).count()==7
    assert all(d.hours_worked==184 and d.days_paid==30 for d in db.query(PayrollComplianceDetail))
    assert sum(p.ips_contributor for p in workers)==2
