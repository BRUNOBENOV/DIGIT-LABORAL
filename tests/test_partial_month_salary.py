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
        gross=1866666,ips_employee=168000,total_discounts=168000,net=1698666)
    db.add(line)
    db.flush()
    detail=PayrollComplianceDetail(payroll_line_id=line.id,period_start=date(2026,2,15),
        period_end=date(2026,2,28),days_worked=12)
    db.add(detail)
    db.commit()
    inputs=dict(kind="salary",month="2026-02",pay_basis="monthly",
        employment_period_id=str(new.id),period_start="2026-02-15",period_end="2026-02-28",
        days_paid="14",days_worked="12",partial_link_reviewed="on",
        partial_link_evidence="Asistencia y recibo del período verificados")
    evidence=verify_partial_salary(new,date(2026,2,1),date(2026,2,28),inputs)
    output=dict(kind="salary",employment_period_id=new.id,partial_link_provenance=evidence,
        gross=line.gross,discounts=line.total_discounts,net=line.net)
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
    response=client.post(url,data=form,follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    assert payroll.status=="Cerrada" and line.net==1698666
    assert old.status=="Cerrado" and settlement.approved_amount==900000
