from datetime import date
import json

import pytest
from sqlalchemy import select

from app.employment_period_service import periods_for_employee
from app.models import ComplianceEvent, EmployeeEvent, SalaryHistory
from app.rehire_activation import stage_activation
from tests.test_labor_suite import web_case
from tests.test_employment_period_service import closed_worker, proposal


def test_activation_transaction_and_rollback_if_communication_fails(web_case,monkeypatch):
    db,company,worker,other,settlement=closed_worker(web_case)
    company.ips_employer_number="123456"
    company.mtess_employer_number="654321"
    worker.branch_id=None
    worker.ips_contributor=True
    db.commit()
    new=proposal(db,company,worker)
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.seniority_from=new.admission_date
    db.commit()
    before=(worker.status,worker.admission_date,worker.termination_date,worker.base_salary)
    kwargs=dict(employee_id=worker.id,allowed_company_ids=[company.id],period_id=new.id,
        today=date(2026,12,2),actor="qa@example.invalid",expected_admission=worker.admission_date,
        expected_termination=worker.termination_date,reason="Contrato de reingreso verificado")
    with pytest.raises(ValueError):
        stage_activation(db,**(kwargs|{"employee_id":other.id}))
    with pytest.raises(ValueError,match="ficha cambió"):
        stage_activation(db,**(kwargs|{"expected_termination":date(2025,12,30)}))
    import app.rehire_activation as service
    original=service.create_entry_drafts
    def fail_after_creation(*args,**kw):
        original(*args,**kw)
        raise ValueError("Fallo simulado de comunicación")
    monkeypatch.setattr(service,"create_entry_drafts",fail_after_creation)
    with pytest.raises(ValueError,match="Fallo simulado"):
        stage_activation(db,**kwargs)
    db.expire_all()
    assert (worker.status,worker.admission_date,worker.termination_date,worker.base_salary)==before
    assert new.status=="Preparado"
    assert not list(db.scalars(select(ComplianceEvent).where(
        ComplianceEvent.source_key.like(f"employee:{worker.id}:period:{new.id}:entry:%"))))
    assert not list(db.scalars(select(SalaryHistory).where(
        SalaryHistory.employee_id==worker.id,SalaryHistory.effective_from==new.admission_date)))
    monkeypatch.setattr(service,"create_entry_drafts",original)
    result=stage_activation(db,**kwargs)
    db.commit()
    assert worker.status=="Activo" and new.status=="Vigente"
    assert worker.admission_date==new.admission_date and worker.termination_date is None
    assert worker.base_salary==4000000
    assert old.status=="Cerrado" and settlement.approved_amount==900000
    assert len(result["draft_ids"])==2
    assert all(db.get(ComplianceEvent,i).status=="Borrador" for i in result["draft_ids"])
    event=db.scalar(select(EmployeeEvent).where(EmployeeEvent.employee_id==worker.id,
        EmployeeEvent.event_type=="Reingreso"))
    assert json.loads(event.detail)["previous"]["termination"]==before[2].isoformat()
    with pytest.raises(ValueError):
        stage_activation(db,**kwargs)


def test_current_link_salary_change_preserves_previous_ledger_and_blocks_closed_month(web_case):
    from fastapi import HTTPException
    from app.models import EmploymentPeriodSalary, Payroll, PayrollLine
    from app.salary_history import record_salary_change
    db,company,worker,_,settlement=closed_worker(web_case)
    company.mtess_employer_number="654321"
    company.ips_employer_number="123456"
    worker.branch_id=None
    db.commit()
    new=proposal(db,company,worker)
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.seniority_from=new.admission_date
    db.commit()
    stage_activation(db,employee_id=worker.id,allowed_company_ids=[company.id],
        period_id=new.id,today=date(2026,12,2),actor="qa@example.invalid",
        expected_admission=worker.admission_date,expected_termination=worker.termination_date,
        reason="Contrato de reingreso verificado")
    db.commit()
    before=list(db.scalars(select(EmploymentPeriodSalary).where(
        EmploymentPeriodSalary.employment_period_id==old.id)))
    args=dict(amount=4500000,effective_from=date(2026,11,1),today=date(2026,12,2),
        reason="Aumento salarial documentado",user_email="qa@example.invalid")
    change=record_salary_change(db,worker,**args)
    db.commit()
    assert change.previous_salary==4000000 and worker.base_salary==4500000
    from app.employment_period_service import period_salary_on
    assert period_salary_on(db,new,date(2026,10,31))==4000000
    assert period_salary_on(db,new,date(2026,11,1))==4500000
    assert list(db.scalars(select(EmploymentPeriodSalary).where(
        EmploymentPeriodSalary.employment_period_id==old.id)))==before
    assert record_salary_change(db,worker,**args) is None
    with pytest.raises(HTTPException):
        record_salary_change(db,worker,**(args|{"effective_from":date(2025,12,1)}))
    with pytest.raises(HTTPException):
        record_salary_change(db,worker,**(args|{"amount":4600000}))
    payroll=Payroll(company_id=company.id,period="2026-12",status="Cerrada")
    db.add(payroll)
    db.flush()
    db.add(PayrollLine(payroll_id=payroll.id,employee_id=worker.id,
        base_salary=4500000,gross=4500000,net=4500000))
    db.commit()
    with pytest.raises(HTTPException,match="remuneraciones aprobadas"):
        record_salary_change(db,worker,**(args|{"effective_from":date(2026,12,1),"amount":4600000}))
    assert settlement.approved_amount==900000
