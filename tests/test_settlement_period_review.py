from datetime import date
from sqlalchemy import select

from app.employment_period_service import periods_for_employee
from app.models import EmployeeExit, FinalSettlement, Vacation
from app.employment_period_review import confirm_vacation_link, recognize_seniority
from app.settlement_vacation_balance import proposal as balance
from tests.test_labor_suite import web_case
from tests.test_employment_period_service import closed_worker, proposal


def test_closed_period_vacation_review_does_not_carry_other_paid_settlement_or_leave(web_case):
    client, *_ = web_case
    db, company, worker, _, first = closed_worker(web_case)
    proposal(db, company, worker, new_admission=date(2026,2,1))
    db.commit()
    old,new = periods_for_employee(db, worker.id)
    old.seniority_from=old.admission_date
    new.seniority_from=new.admission_date
    first.status="Pagada"
    first.payment_amount=first.approved_amount
    first.payment_date=date(2026,1,5)
    # A synthetic second closed relationship tests documentary isolation.
    second_exit=EmployeeExit(company_id=company.id,employee_id=worker.id,
        effective_date=date(2026,10,31),reason="resignation",initiated_by="Trabajador",status="Efectivo")
    db.add(second_exit)
    db.flush()
    new.status="Cerrado"
    new.termination_date=second_exit.effective_date
    new.employee_exit_id=second_exit.id
    worker.admission_date=new.admission_date
    worker.termination_date=new.termination_date
    second=FinalSettlement(company_id=company.id,employee_id=worker.id,
        employee_exit_id=second_exit.id,status="Pendiente de Cálculo")
    v=Vacation(employee_id=worker.id,period_year=2024,entitled_days=12,used_days=12,
        status="Completada",start_date=date(2024,2,1),end_date=date(2024,2,12))
    db.add_all([second,v])
    db.commit()
    confirm_vacation_link(db,employee_id=worker.id,allowed_company_ids=[company.id],
        vacation_id=v.id,period_id=old.id,reason="Respaldo histórico verificado",actor="qa@example.invalid")
    db.commit()
    result=balance(db,worker,new.termination_date,"resignation",review_period_id=new.id)
    assert result["available"] and result["simple"]==0 and result["double"]==0
    previous=balance(db,worker,old.termination_date,"resignation",review_period_id=old.id)
    assert not previous["available"] and any("pagada" in e for e in previous["errors"])
    response=client.get(f"/app/final-settlements/{second.id}")
    assert response.status_code==200,response.text
    assert "Datos propios del egreso" in response.text
    assert "Revisión documental de vacaciones causadas" in response.text
    assert first.approved_amount==900000 and first.status=="Pagada"
