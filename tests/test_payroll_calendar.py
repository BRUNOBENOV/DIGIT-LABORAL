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
    assert calendar_proposal("2027-01")["hours"] == 200
    assert calendar_proposal("2027-03")["hours"] == 192
    assert calendar_proposal("2027-01")["calendar_notice"]
    with pytest.raises(ValueError):
        calendar_proposal("2025-01")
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
    path=f"/app/payrolls/{payroll.id}"
    monkeypatch.setattr(main,"current_paraguay_date",lambda:date(2026,11,15))
    preview=client.get(path)
    assert preview.status_code==200,preview.text
    preview_form=BeautifulSoup(preview.text,"html.parser").select_one(f'form[action="{path}/lines/{lines[0].id}"]')
    for name,value in {"period_start":"2026-11-01","period_end":"2026-11-30","days_paid":"30","days_worked":"25","hours_worked":"200","payment_method":"Efectivo"}.items():
        field=preview_form.select_one(f'[data-forecast-field="{name}"]')
        assert field["value"]==value
        assert not field.has_attr("name")
        assert not preview_form.select_one(f'[name="{name}"]')
    assert not preview_form.select_one('[name="calendar_line_confirmed"]')
    assert not BeautifulSoup(preview.text,"html.parser").select_one('form[data-payroll-calendar-confirm]')
    assert db.query(PayrollComplianceDetail).count()==0
    monkeypatch.setattr(main,"current_paraguay_date",lambda:date(2026,12,3))
    response=client.get(path)
    assert response.status_code==200,response.text
    soup=BeautifulSoup(response.text,"html.parser")
    form=soup.select_one(f'form[action="{path}/lines/{lines[0].id}"]')
    for name,value in {"period_start":"2026-11-01","period_end":"2026-11-30","days_paid":"30","days_worked":"25","hours_worked":"200"}.items():
        assert form.select_one(f'[name="{name}"]')["value"]==value
    assert form.select_one('[name="calendar_line_confirmed"]')
    assert form.select_one('[name="payment_method"]')["value"]=="Efectivo"
    assert soup.select_one('form[data-payroll-calendar-confirm] select[name="payment_method"] option[selected]')["value"]=="1"
    assert "Modalidad no mensual o contrato parcial." in response.text
    other_form=soup.select_one(f'form[action="{path}/lines/{lines[1].id}"]')
    for name,value in {"period_start":"2026-11-01","period_end":"2026-11-30","days_paid":"","days_worked":"","hours_worked":"","payment_method":"Efectivo"}.items():
        assert other_form.select_one(f'[name="{name}"]')["value"]==value
    assert other_form.select_one('[name="calendar_line_confirmed"]').has_attr("required")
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
    # No full proposals remain, but the independent reference must still prefill.
    page=client.get(path)
    assert page.status_code==200,page.text
    form=BeautifulSoup(page.text,"html.parser").select_one(f'form[action="{path}/lines/{lines[1].id}"]')
    assert form.select_one('[name="period_start"]')["value"]=="2026-11-01"
    assert form.select_one('[name="period_end"]')["value"]=="2026-11-30"
    assert form.select_one('[name="calendar_line_confirmed"]').has_attr("required")
    assert db.query(PayrollComplianceDetail).count()==1
    monkeypatch.setattr(main,"current_paraguay_date",lambda:date(2026,11,15))
    page=client.get(path)
    form=BeautifulSoup(page.text,"html.parser").select_one(f'form[action="{path}/lines/{lines[1].id}"]')
    assert form.select_one('[name="period_start"]')["value"]==""
    assert not form.select_one('[name="calendar_line_confirmed"]')
    assert db.query(PayrollComplianceDetail).count()==1


def test_zero_night_placeholders_are_not_night_work():
    from app.payroll_calendar import has_night_schedule
    assert not has_night_schedule("Mañana: 07:00–12:00 · Tarde: 13:00–16:00 · Noche: 00:00–00:00")
    assert not has_night_schedule("Noche: 0–0 · Complementario: 00:00–00:00")
    assert not has_night_schedule("Noche: —–—")
    assert not has_night_schedule("Mañana: 07:00–12:00 · Tarde: 13:00–16:00 · Noche: :–: · Complementario: :–:")
    assert has_night_schedule("Noche: 22:00–:")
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


def test_independent_calendar_references_preserve_real_exceptions():
    from datetime import date
    from types import SimpleNamespace as N
    from app.payroll_calendar import calendar_reference_fields, proposals_for_payroll
    class DB:
        def scalars(self, statement):
            return []
    payroll=N(status="Borrador",period="2026-11",company_id=1)
    def row(i, frequency="Mensual", admission=date(2020,1,1), absence=0, overtime=0):
        return N(id=i,employee_id=i,employee=N(id=i,company_id=1,payment_frequency=frequency,
            admission_date=admission,termination_date=None,contract_type="Tiempo indefinido",ips_contributor=i%2==0),
            absences_discount=absence,overtime=overtime,other_discount=0)
    lines=[row(1,absence=100),row(2,"Jornal"),row(3,admission=date(2026,11,10)),row(4),row(5),row(6,overtime=500),row(7)]
    review={"sources":{5:99},"conflicts":[],"mixed_links":{},"issues":{
        7:["Sin datos complementarios de asistencia y pago registrados.","Hay novedades, anticipos o vacaciones del período. Revisar las fuentes antes del cierre."]},
        "attendance_review":set()}
    details={4:object()}
    proposals=proposals_for_payroll(DB(),payroll,lines,details,review)
    assert set(proposals)=={6,7}
    refs=calendar_reference_fields(DB(),payroll,lines,details,review,proposals)
    assert set(refs)=={1,2,3}
    assert refs[1]["start"]=="2026-11-01" and refs[1]["hours"]==""
    assert refs[2]["paid"]=="" and refs[2]["end"]=="2026-11-30"
    assert refs[3]["start"]=="2026-11-10" and refs[3]["paid"]==""
    assert calendar_reference_fields(DB(),N(status="Cerrada"),lines,details,review,proposals)=={}


def test_missing_legacy_hours_use_provisional_reference():
    from types import SimpleNamespace as N
    from app.payroll_calendar import standard_schedule_proposal
    p, provisional = standard_schedule_proposal("2026-11", N(daily_hours=0, weekly_hours=0), "diurno", "legajo")
    assert provisional and p["days"] == 25 and p["hours"] == 200
    p, provisional = standard_schedule_proposal("2026-11", N(daily_hours=0, weekly_hours=44), "diurno", "legajo")
    assert provisional and p["hours"] == 184
    p, provisional = standard_schedule_proposal("2026-11", N(daily_hours=8, weekly_hours=40), "diurno", "48")
    assert not provisional and p["hours"] == 168
    with pytest.raises(ValueError):
        standard_schedule_proposal("2026-11", N(daily_hours=6, weekly_hours=40), "diurno", "legajo")


def test_collective_reference_confirmation_is_atomic_and_preserves_amounts(web_case, monkeypatch):
    from datetime import date
    from app import main
    from app.models import Employee, Payroll, PayrollLine, PayrollComplianceDetail
    from app.payroll_calendar import proposal_digest, calendar_reference_fields, proposals_for_payroll
    from app.payroll_review import review_payroll
    from tests.test_labor_suite import token
    from bs4 import BeautifulSoup
    client, db, _, company, worker, _ = web_case
    worker.admission_date = date(2020,1,1)
    worker.payment_frequency = "Jornal"
    worker.ips_contributor = False
    other = Employee(company_id=company.id, full_name="Jornalero colectivo", document_number="90000017",
                     admission_date=date(2020,1,1), payment_frequency="Jornal", ips_contributor=True)
    db.add(other); db.flush()
    payroll = Payroll(company_id=company.id, period="2026-11")
    db.add(payroll); db.flush()
    lines = [PayrollLine(payroll_id=payroll.id, employee_id=p.id, base_salary=1000000, gross=1000000,
                         ips_base=1000000 if p.ips_contributor else 0,
                         ips_employee=90000 if p.ips_contributor else 0,
                         total_discounts=90000 if p.ips_contributor else 0,
                         net=910000 if p.ips_contributor else 1000000) for p in (worker, other)]
    db.add_all(lines); db.commit()
    monkeypatch.setattr(main,"current_paraguay_date",lambda:date(2026,12,3))
    path=f"/app/payrolls/{payroll.id}"
    page=client.get(path)
    assert page.status_code==200, page.text
    soup=BeautifulSoup(page.text,"html.parser")
    form=soup.select_one(f'form[action="{path}/confirm-calendar-references"]')
    assert form is not None and len(form.select('[name="selected_ids"]'))==2
    review=review_payroll(db,payroll,lines,{})
    proposals=proposals_for_payroll(db,payroll,lines,{},review)
    refs=calendar_reference_fields(db,payroll,lines,{},review,proposals)
    ids=[str(line.id) for line in lines]
    data={"csrf_token":token(client,path),"reference_digest":proposal_digest(refs),"payment_method":"3",
          "reference_ids":ids,"selected_ids":ids,"reference_days":["20","22"],
          "reference_hours":["160","176"],"reference_paid":["",""]}
    url=path+"/confirm-calendar-references"
    assert client.post(url,data=data).status_code==422
    assert client.post(url,data=data | {"confirmed":"si","reference_hours":["160","999"]}).status_code==422
    assert db.query(PayrollComplianceDetail).count()==0
    assert client.post(url,data=data | {"confirmed":"si","reference_paid":["30",""]}).status_code==422
    assert db.query(PayrollComplianceDetail).count()==0
    response=client.post(url,data=data | {"confirmed":"si"},follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    details=db.query(PayrollComplianceDetail).order_by(PayrollComplianceDetail.payroll_line_id).all()
    assert [(d.days_worked,d.hours_worked,d.days_paid) for d in details]==[(20,160,None),(22,176,None)]
    assert [line.net for line in lines]==[1000000,910000]
    assert client.post(url,data=data | {"confirmed":"si"}).status_code==409


def test_legacy_schedule_intervals_recover_missing_daily_hours():
    from types import SimpleNamespace as N
    from app.payroll_calendar import recorded_daytime_hours, standard_schedule_proposal, daytime_shift
    schedule = "Mañana: 07:00–12:00 · Tarde: 13:00–16:00 · Noche: 00:00–00:00"
    assert recorded_daytime_hours(schedule) == 8
    assert daytime_shift("Jornada diurna")
    assert not daytime_shift("Nocturno")
    p, provisional = standard_schedule_proposal("2026-11", N(daily_hours=9, weekly_hours=44, work_schedule=schedule), "diurno", "legajo")
    assert provisional and p["hours"] == 184
    assert recorded_daytime_hours("Mañana: 07:00–12:00 · Tarde: 11:00–15:00") is None


def test_special_shift_reference_does_not_join_ordinary_bulk():
    from datetime import date
    from types import SimpleNamespace as N
    from app.payroll_calendar import calendar_reference_fields, proposals_for_payroll
    class DB:
        def scalars(self, statement):
            return [N(employee_id=1, salary_type="Mensual", shift="Nocturno", daily_hours=7,
                      weekly_hours=42, work_schedule="Noche: 22:00–05:00")]
    payroll=N(status="Borrador",period="2026-11",company_id=1)
    worker=N(id=1,company_id=1,payment_frequency="Mensual",admission_date=date(2020,1,1),
             termination_date=None,contract_type="Tiempo indefinido")
    line=N(id=1,employee_id=1,employee=worker,absences_discount=0,other_discount=0)
    review={"sources":{},"conflicts":[],"issues":{},"attendance_review":set()}
    proposals=proposals_for_payroll(DB(),payroll,[line],{},review)
    assert not proposals
    ref=calendar_reference_fields(DB(),payroll,[line],{},review,proposals)[1]
    assert ref["days"]==25 and ref["hours"]==175 and ref["paid"]==30
    assert calendar_reference_fields(DB(),payroll,[line],{1:object()},review,proposals)=={}


def test_special_legacy_monthly_workers_receive_automatic_editable_calendar():
    from datetime import date
    from types import SimpleNamespace as N
    from app.payroll_calendar import calendar_reference_fields, proposals_for_payroll
    class DB:
        def scalars(self, statement):
            return [N(employee_id=i, salary_type="Mensual", shift="Nocturno",
                      daily_hours=0, weekly_hours=0, work_schedule="Noche: 22:00–05:00")
                    for i in range(1,17)]
    payroll=N(status="Borrador",period="2026-11",company_id=1)
    lines=[N(id=i,employee_id=i,employee=N(id=i,company_id=1,payment_frequency="Mensual",
        admission_date=date(2020,1,1),termination_date=None,contract_type="Tiempo indefinido"),
        absences_discount=0,other_discount=0) for i in range(1,20)]
    review={"sources":{},"conflicts":[],"issues":{},"attendance_review":set()}
    proposals=proposals_for_payroll(DB(),payroll,lines,{},review)
    assert set(proposals)=={17,18,19}
    refs=calendar_reference_fields(DB(),payroll,lines,{},review,proposals)
    assert len(refs)==16
    assert all((r["days"],r["hours"],r["paid"])==(25,200,30) for r in refs.values())
    assert all("provisional" in r["schedule_source"] for r in refs.values())
    refs44=calendar_reference_fields(DB(),payroll,lines,{},review,proposals,schedule_choice="44")
    assert all((r["days"],r["hours"])==(25,184) for r in refs44.values())
    refs40=calendar_reference_fields(DB(),payroll,lines,{},review,proposals,schedule_choice="40")
    assert all((r["days"],r["hours"])==(21,168) for r in refs40.values())
    lines[0].absences_discount=100
    refs=calendar_reference_fields(DB(),payroll,lines,{},review,proposals)
    assert refs[1]["days"]=="" and refs[1]["hours"]==""
    review["attendance_review"]={2}
    refs=calendar_reference_fields(DB(),payroll,lines,{},review,proposals)
    assert refs[2]["hours"]==""
    assert 3 not in calendar_reference_fields(DB(),payroll,lines,{3:object()},review,proposals)


def test_closed_unpublished_payroll_can_add_only_missing_attendance(web_case, monkeypatch):
    from datetime import UTC, date, datetime
    from app import main
    from app.models import Payroll, PayrollLine, PayrollComplianceDetail
    from app.payroll_calendar import proposal_digest, proposals_for_payroll
    from app.payroll_review import review_payroll
    from tests.test_labor_suite import token
    client, db, user, company, worker, _ = web_case
    worker.admission_date = date(2020,1,1)
    worker.payment_frequency = "Mensual"
    worker.ips_contributor = True
    payroll = Payroll(company_id=company.id, period="2026-11", status="Cerrada",
        closed_at=datetime(2026,12,1,tzinfo=UTC), total_gross=1000000, total_net=910000,
        total_discounts=90000, total_ips_employee=90000)
    db.add(payroll); db.flush()
    line=PayrollLine(payroll_id=payroll.id,employee_id=worker.id,base_salary=1000000,
        gross=1000000,ips_base=1000000,ips_rate=9,ips_employee=90000,total_discounts=90000,net=910000)
    db.add(line);db.commit()
    monkeypatch.setattr(main,"current_paraguay_date",lambda:date(2026,12,3))
    path=f"/app/payrolls/{payroll.id}"
    page=client.get(path)
    assert page.status_code==200,page.text
    assert "Nómina cerrada sin exportación oficial" in page.text
    review=review_payroll(db,payroll,[line],{})
    proposals=proposals_for_payroll(db,payroll,[line],{},review,allow_closed=True)
    assert line.id in proposals
    data={"csrf_token":token(client,path),"calendar_digest":proposal_digest(proposals),
          "payment_method":"1","confirmed":"si"}
    assert client.post(path+"/confirm-calendar",data=data).status_code==409
    from app.models import IntegrationBatch
    batch=IntegrationBatch(studio_id=company.studio_id,company_id=company.id,authority="REOP",
        batch_type="Importación de salarios",period=payroll.period,status="Generado")
    db.add(batch);db.commit()
    assert client.post(path+"/confirm-calendar",data=data | {"closed_supplement":"si"}).status_code==409
    assert db.query(PayrollComplianceDetail).count()==0
    db.delete(batch);db.commit()
    response=client.post(path+"/confirm-calendar",data=data | {"closed_supplement":"si"},follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    detail=db.query(PayrollComplianceDetail).filter_by(payroll_line_id=line.id).one()
    assert detail.days_worked==25 and detail.hours_worked==200 and detail.payment_method=="Efectivo"
    assert payroll.status=="Cerrada" and payroll.closed_at.date()==date(2026,12,1)
    assert line.net==910000 and payroll.total_net==910000
    assert client.post(path+"/confirm-calendar",data=data | {"closed_supplement":"si"}).status_code==409
    assert db.query(PayrollComplianceDetail).count()==1


def test_payroll_salary_events_exclude_ips_no_without_excluding_internal_wages(web_case):
    from datetime import date
    from app.models import Employee, Payroll, PayrollLine, ComplianceEvent
    from tests.test_labor_suite import token
    client, db, _, company, worker, _ = web_case
    worker.admission_date = date(2020,1,1)
    worker.ips_contributor = True
    worker.status = "Activo"
    other = Employee(company_id=company.id, full_name="Sin IPS sintético", document_number="90000025",
                     admission_date=date(2020,1,1), base_salary=3500000, ips_contributor=False, status="Activo")
    db.add(other);db.commit()
    csrf = token(client,"/app/payrolls")
    response = client.post("/app/payrolls",data={"csrf_token":csrf,"company_id":str(company.id),"period":"2026-11"},follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    payroll=db.query(Payroll).filter_by(company_id=company.id,period="2026-11").one()
    assert {line.employee_id for line in db.query(PayrollLine).filter_by(payroll_id=payroll.id)}=={worker.id,other.id}
    events=db.query(ComplianceEvent).filter(ComplianceEvent.source_key.startswith(f"payroll:{payroll.id}:")).all()
    assert {(event.employee_id,event.authority) for event in events}=={(worker.id,"REOP"),(worker.id,"REI")}
    for authority,event_type in (("REOP","Liquidación salarial"),("REI","Declaración salarial")):
        response=client.post("/app/compliance/events",data={"csrf_token":csrf,"company_id":str(company.id),
            "employee_id":str(other.id),"authority":authority,"event_type":event_type},follow_redirects=False)
        assert response.status_code==422,response.text


def test_multiyear_law_and_explicit_decrees():
    from datetime import date
    from app.national_holidays import national_holidays, easter_sunday
    assert easter_sunday(2027) == date(2027, 3, 28)
    base = national_holidays(2027)
    assert len(base) == 13
    assert date(2027, 3, 25) in base and date(2027, 3, 26) in base
    assert date(2027, 6, 20) in base
    assert calendar_proposal("2027-06")["hours"] == 200  # Sunday holiday not deducted twice
    assert easter_sunday(2028) == date(2028, 4, 16)
    assert date(2028, 4, 13) in national_holidays(2028)
    moved = national_holidays(2027, {"transfers": [(date(2027, 6, 20), date(2027, 6, 21), "Decreto de prueba")], "extras": [(date(2027, 12, 7), "Feriado de prueba", "Decreto de prueba")]})
    assert date(2027, 6, 20) not in moved and date(2027, 6, 21) in moved
    assert date(2027, 12, 7) in moved and date(2027, 12, 7) not in base
    with pytest.raises(ValueError):
        national_holidays(2027, {"transfers": [(date(2027, 12, 25), date(2027, 12, 27), "Decreto de prueba")]})
    with pytest.raises(ValueError):
        national_holidays(2027, {"extras": [(date(2027, 1, day), "Prueba", "Decreto de prueba") for day in (2, 3, 4, 5)]})


def test_draft_receipts_autofill_calendar_without_persisting(web_case):
    from datetime import date
    import fitz
    from app.models import Payroll, PayrollLine, PayrollComplianceDetail
    from app.payroll_calendar import receipt_calendar_previews
    client, db, _, company, employee, _ = web_case
    employee.admission_date = date(2020, 1, 1)
    employee.payment_frequency = "Mensual"
    payroll = Payroll(company_id=company.id, period="2026-12")
    db.add(payroll); db.flush()
    line = PayrollLine(payroll_id=payroll.id, employee_id=employee.id,
                       base_salary=1000000, gross=1000000, ips_base=1000000,
                       ips_rate=9, ips_employee=90000, total_discounts=90000, net=910000)
    db.add(line); db.commit()
    p = receipt_calendar_previews(db, payroll, [line], {})[line.id]
    assert (p.days_worked, p.days_paid, p.hours_worked, p.pieces_or_tasks, p.payment_method) == (24, 30, 192, 0, "Efectivo")
    response = client.get(f"/app/payrolls/{payroll.id}/recibos.pdf")
    assert response.status_code == 200, response.text
    with fitz.open(stream=response.content, filetype="pdf") as doc:
        for page in doc:
            assert "PROVISORIO" in page.get_text()
            assert "192" in page.get_text()
            assert "Efectivo" in page.get_text()
    assert db.query(PayrollComplianceDetail).count() == 0
    assert line.net == 910000
    employee.status = "Desvinculado"
    employee.termination_date = None
    db.commit()
    assert receipt_calendar_previews(db, payroll, [line], {}) == {}


def test_reop_exports_saved_pieces(monkeypatch):
    from app.official_salary_import import prepare_import
    from tests.test_official_salary_import import fixture_records
    company, _, _, detail = fixture_records(monkeypatch)
    detail.pieces_or_tasks = 12
    rows, errors = prepare_import(None, company, "2026-10", "REOP", payment_code="auto")
    assert not errors, errors
    assert rows[0][6] == 12
    detail.pieces_or_tasks = -1
    _, errors = prepare_import(None, company, "2026-10", "REOP", payment_code="auto")
    assert any("piezas" in error for error in errors)
