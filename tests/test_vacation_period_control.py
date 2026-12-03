from datetime import date

from sqlalchemy import select

from app.employment_period_service import periods_for_employee
from app.models import EmploymentVacationLink, Vacation
from app.vacation_control import employee_control
from tests.test_labor_suite import web_case, token
from tests.test_employment_period_service import closed_worker, proposal


def test_current_vacation_control_and_attribution_exclude_previous_link(web_case):
    client,*_=web_case
    db,company,worker,_,settlement=closed_worker(web_case)
    proposal(db,company,worker,new_admission=date(2026,2,1))
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.status="Vigente"
    new.seniority_from=new.admission_date
    worker.status="Activo"
    worker.admission_date=new.admission_date
    worker.termination_date=None
    db.commit()
    historical=Vacation(employee_id=worker.id,period_year=2025,entitled_days=12,used_days=12,
        status="Completada",start_date=date(2025,2,1),end_date=date(2025,2,12))
    db.add(historical)
    db.flush()
    db.add(EmploymentVacationLink(employment_period_id=old.id,vacation_id=historical.id,
        reason="Respaldo histórico comprobado",created_by="qa@example.invalid"))
    db.commit()
    view=employee_control(db,worker,date(2027,2,1))
    assert not view.get("period_error")
    assert len(view["periods"])==1 and view["periods"][0]["year"]==2027
    assert view["periods"][0]["used"]==0
    assert historical.used_days==12 and settlement.approved_amount==900000


def test_historical_vacation_detail_uses_confirmed_link_not_rehire_date(web_case):
    from app.vacation_control import record_period_context
    client,*_=web_case
    db,company,worker,_,settlement=closed_worker(web_case)
    proposal(db,company,worker,new_admission=date(2026,2,1))
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    old.seniority_from=old.admission_date
    new.status="Vigente"
    new.seniority_from=new.admission_date
    worker.status="Activo"
    worker.admission_date=new.admission_date
    worker.termination_date=None
    historical=Vacation(employee_id=worker.id,period_year=2025,entitled_days=12,used_days=12,
        status="Completada",start_date=date(2025,2,1),end_date=date(2025,2,12))
    db.add(historical)
    db.commit()
    before=record_period_context(db,historical)
    assert before["period_from"] is None and before["state"]=="Pendiente"
    from app.unified_labor_history import vacation_history_page
    def history_row():
        page=vacation_history_page(db,[company.id],employee_id=worker.id,source="current")
        return next(row for row in page["rows"] if row["id"]==historical.id)
    assert history_row()["period_from"] is None
    assert history_row()["period_context"]["state"]=="Pendiente"
    url=f"/app/vacations/{historical.id}"
    response=client.get(url)
    assert response.status_code==200,response.text
    assert "Atribución al vínculo pendiente" in response.text
    link=EmploymentVacationLink(employment_period_id=old.id,vacation_id=historical.id,
        reason="Respaldo histórico comprobado",created_by="qa@example.invalid")
    db.add(link)
    db.commit()
    context=record_period_context(db,historical)
    assert context["period_from"]==date(2024,1,1)
    assert context["period_to"]==date(2025,1,1)
    assert context["period_id"]==old.id
    assert history_row()["period_from"]==date(2024,1,1)
    assert history_row()["period_to"]==date(2025,1,1)
    assert history_row()["period_context"]["period_id"]==old.id
    assert "Vínculo confirmado" in client.get(url).text
    old.seniority_from=date(2017,1,1)
    assert record_period_context(db,historical)["state"]=="Revisión necesaria"
    old.seniority_from=old.admission_date
    link.employment_period_id=new.id
    assert record_period_context(db,historical)["period_from"] is None
    db.rollback()
    assert historical.used_days==12 and settlement.approved_amount==900000
