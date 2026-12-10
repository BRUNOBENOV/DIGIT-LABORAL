from datetime import date
import pytest

from app.employment_period_service import periods_for_employee, validate_professional_period
from app.models import EmployeeExit
from tests.test_labor_suite import web_case
from tests.test_employment_period_service import closed_worker, proposal


def test_professional_current_link_salary_and_settlement_adapter(web_case):
    db,company,worker,other,first=closed_worker(web_case)
    proposal(db,company,worker)
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.status="Vigente"
    new.seniority_from=new.admission_date
    worker.status="Activo"
    worker.admission_date=new.admission_date
    worker.termination_date=None
    db.commit()
    assert validate_professional_period(db,worker,{"kind":"salary","month":"2026-03"}).id==new.id
    with pytest.raises(ValueError):
        validate_professional_period(db,worker,{"kind":"salary","month":"2025-12"})
    with pytest.raises(ValueError,match="identificador"):
        validate_professional_period(db,worker,{"kind":"salary","month":"2026-03","employment_period_id":str(old.id)})
    second=EmployeeExit(company_id=company.id,employee_id=worker.id,
        effective_date=date(2026,10,31),reason="resignation",initiated_by="Trabajador",status="Efectivo")
    db.add(second)
    db.flush()
    new.status="Cerrado"
    new.termination_date=second.effective_date
    new.employee_exit_id=second.id
    worker.status="Desvinculado"
    worker.termination_date=second.effective_date
    db.commit()
    data=dict(kind="settlement",start_date="2026-02-01",end_date="2026-10-31",
        employee_exit_id=str(second.id),reason="resignation",average_origin="manual",annual_origin="manual")
    assert validate_professional_period(db,worker,data).id==new.id
    with pytest.raises(ValueError,match="remuneraciones"):
        validate_professional_period(db,worker,data|{"annual_origin":"payroll"})
    with pytest.raises(ValueError):
        validate_professional_period(db,worker,data|{"employee_exit_id":str(old.employee_exit_id)})
    assert first.approved_amount==900000


def test_current_salary_month_prefill_with_unresolved_seniority(web_case):
    from app.salary_month_defaults import salary_month_defaults
    from app.models import EmploymentPeriodSalary
    db, company, worker, other, first = closed_worker(web_case)
    proposal(db,company,worker)
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.status="Vigente"
    new.seniority_from=None
    worker.status="Activo"
    worker.admission_date=new.admission_date
    worker.termination_date=None
    db.commit()
    expected = db.query(EmploymentPeriodSalary).filter_by(employment_period_id=new.id).one().amount
    values=salary_month_defaults(db,worker,new.admission_date.strftime("%Y-%m"))
    assert values["salary"]==str(expected)
    assert values["period_start"]==new.admission_date.isoformat()
    assert values["seniority_pending"]
    assert validate_professional_period(db,worker,{"kind":"salary","month":"2026-03"}).id==new.id
    with pytest.raises(ValueError):
        validate_professional_period(db,worker,{"kind":"salary","month":"2025-12"})
