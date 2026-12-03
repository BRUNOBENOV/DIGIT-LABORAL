from datetime import date
import json
import pytest
from sqlalchemy import select

from app.models import CalculationRecord, Document, EmployeeExit, SalaryHistory
from app.employment_period_service import periods_for_employee, validate_professional_period
from app.rehire_activation import activate_verified_rehire
from app.same_month_rehire import verified_prior_receipt
from app.mixed_payroll_sources import employee_mixed_receipt_inventory
from tests.test_employment_period_service import closed_worker, proposal
from tests.test_labor_suite import web_case, salary, token


def test_same_month_rehire_separates_approved_salary_segments(web_case):
    client,*_=web_case
    db,company,worker,_,settlement=closed_worker(web_case)
    company.mtess_employer_number="654321"
    company.ips_employer_number="123456"
    worker.branch_id=None
    worker.ips_contributor=True
    worker.payment_frequency="Mensual"
    worker.termination_date=date(2026,1,10)
    db.get(EmployeeExit,settlement.employee_exit_id).effective_date=worker.termination_date
    db.add(SalaryHistory(employee_id=worker.id,previous_salary=0,new_salary=3500000,
        effective_from=worker.admission_date,reason="Salario documentado"))
    final=CalculationRecord(company_id=company.id,employee_id=worker.id,
        calculation_type="suite_settlement",reference_period="2026-01-10",
        source="Centro laboral",status="Aprobado",amount=900000,
        input_json=json.dumps(dict(kind="settlement",start_date=worker.admission_date.isoformat(),
            end_date=worker.termination_date.isoformat(),days_paid="0")),
        result_json=json.dumps(dict(kind="settlement",partial=False,gross=900000,discounts=0,net=900000,
            earnings=[dict(label="Aguinaldo proporcional",amount=900000)],deductions=[])))
    document=Document(company_id=company.id,employee_id=worker.id,title="Recibo de egreso",
        stored_name="test.pdf",original_name="test.pdf",content_type="application/pdf",content_bytes=b"%PDF-test")
    db.add_all([final,document])
    db.flush()
    settlement.calculation_record_id=final.id
    settlement.status="Pagada"
    settlement.payment_amount=900000
    settlement.payment_date=date(2026,1,11)
    settlement.receipt_document_id=document.id
    db.commit()
    new=proposal(db,company,worker,new_admission=date(2026,1,20))
    new.seniority_from=new.admission_date
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    args=dict(employee_id=worker.id,allowed_company_ids=[company.id],period_id=new.id,
        today=date(2026,12,3),actor="qa",expected_admission=worker.admission_date,
        expected_termination=worker.termination_date,reason="Reingreso con tramos y egreso revisados")
    with pytest.raises(ValueError,match="recibo salarial"):
        activate_verified_rehire(db,**args)
    # Match the HTTP failure path: end the outer transaction after the rejected savepoint.
    # The request client uses an independent SQLite connection.
    db.rollback()
    def save_and_approve(link,base,start,end,days):
        path=f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={worker.id}&month=2026-01"
        form=salary(company_id=str(company.id),employee_id=str(worker.id),month="2026-01",
            salary=str(base),days_paid=str(days),days_worked=str(days),hours_worked=str(days*8),
            period_start=start,period_end=end,payment_method="Transferencia",
            partial_link_reviewed="on",partial_link_evidence="Asistencia y remuneración de este tramo verificadas",
            csrf_token=token(client,path))
        assert validate_professional_period(db,worker,form).id==link.id
        db.rollback()  # Release fixture connection before the independent HTTP write.
        response=client.post("/app/liquidaciones/guardar",data=form,follow_redirects=False)
        assert response.status_code==303,response.text[:500]
        db.expire_all()
        item=db.scalar(select(CalculationRecord).where(CalculationRecord.employee_id==worker.id,
            CalculationRecord.calculation_type=="suite_salary").order_by(CalculationRecord.id.desc()))
        item_id=item.id
        db.rollback()  # Do not hold a reader transaction during approval.
        csrf=token(client,f"/app/liquidaciones/{item_id}")
        response=client.post(f"/app/calculations/{item_id}/status",data={"csrf_token":csrf,"status":"Aprobado"},follow_redirects=False)
        assert response.status_code==303,response.text[:500]
        db.expire_all()
        assert item.status=="Aprobado"
        assert json.loads(item.result_json)["employment_period_id"]==link.id
        return item
    previous=save_and_approve(old,3500000,"2026-01-01","2026-01-10",10)
    assert verified_prior_receipt(db,worker,[old,new],new).id==previous.id
    before=(previous.input_json,previous.result_json,previous.amount,previous.status)
    activate_verified_rehire(db,**args)
    db.commit()
    assert worker.status=="Activo" and new.status=="Vigente"
    current=save_and_approve(new,4000000,"2026-01-20","2026-01-31",12)
    inventory=employee_mixed_receipt_inventory(db,worker,[old,new],2026,1)
    assert inventory["complete"]
    assert [row["receipt_id"] for row in inventory["rows"]]==[previous.id,current.id]
    assert inventory["totals"]["net"]==previous.amount+current.amount
    assert (previous.input_json,previous.result_json,previous.amount,previous.status)==before
    assert settlement.payment_amount==900000
