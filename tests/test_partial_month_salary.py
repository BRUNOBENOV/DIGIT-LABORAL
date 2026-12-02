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
