from datetime import date
import json

import pytest
from sqlalchemy import select

from app.employment_period_service import periods_for_employee
from app.models import EmployeeExit, EmploymentPayrollReconciliation, Payroll, PayrollLine
from app.payroll_period_reconciliation import confirm_allocation, reconciliation_state
from tests.test_labor_suite import web_case, token
from tests.test_employment_period_service import closed_worker, proposal


def test_closed_payroll_reconciliation_exact_sum_and_immutable_history(web_case):
    client, *_ = web_case
    db, company, worker, other, settlement = closed_worker(web_case)
    exit_record = db.get(EmployeeExit, settlement.employee_exit_id)
    exit_record.effective_date = date(2026, 1, 10)
    worker.termination_date = exit_record.effective_date
    db.commit()
    proposal(db, company, worker, new_admission=date(2026, 1, 20))
    db.commit()
    old, new = periods_for_employee(db, worker.id)
    # Effective second link is synthetic test data only.
    new.status = "Vigente"
    new.seniority_from = new.admission_date
    worker.status = "Activo"
    worker.admission_date = new.admission_date
    worker.termination_date = None
    payroll = Payroll(company_id=company.id, period="2026-01", status="Cerrada")
    db.add(payroll)
    db.flush()
    line = PayrollLine(payroll_id=payroll.id, employee_id=worker.id, gross=2000000,
        base_salary=2000000, ips_employee=180000, total_discounts=180000, net=1820000,
        ips_base=2000000, ips_rate=9)
    db.add(line)
    db.commit()
    rows = [dict(employment_period_id=old.id, gross=800000, ips_employee=72000, total_discounts=72000, net=728000),
            dict(employment_period_id=new.id, gross=1200000, ips_employee=108000, total_discounts=108000, net=1092000)]
    args = dict(employee_id=worker.id, allowed_company_ids=[company.id], payroll_line_id=line.id,
                allocations=rows, reason="Recibos y pagos originales verificados", actor="qa@example.invalid")
    with pytest.raises(ValueError):
        confirm_allocation(db, **(args | {"allocations":[rows[0], rows[0]]}))
    with pytest.raises(ValueError):
        confirm_allocation(db, **(args | {"allocations":[rows[0], rows[1] | {"gross": 1300000, "net":1192000}]}))
    with pytest.raises(ValueError):
        confirm_allocation(db, **(args | {"employee_id":other.id}))
    path = f"/app/employees/{worker.id}/period-review?month=2026-01"
    assert "Distribución de nómina entre vínculos" in client.get(path).text
    payroll_page=f"/app/payrolls/{payroll.id}"
    pending_page=client.get(payroll_page)
    assert pending_page.status_code==200,pending_page.text
    assert "Vínculos · Pendiente" in pending_page.text
    assert "Consultar distribución por vínculo" in pending_page.text
    from urllib.parse import urlencode
    pairs = [("csrf_token",token(client,path)),("reason",args["reason"]),("acknowledgment","confirm")]
    for row in rows:
        pairs.append(("period_id",str(row["employment_period_id"])))
        pairs.extend((f,str(row[f])) for f in ("gross","ips_employee","total_discounts","net"))
    url = f"/app/employees/{worker.id}/period-review/payroll/{line.id}/reconcile"
    response = client.post(url, content=urlencode(pairs),headers={"Content-Type":"application/x-www-form-urlencoded"},follow_redirects=False)
    assert response.status_code == 303, response.text
    db.expire_all()
    record = db.scalar(select(EmploymentPayrollReconciliation))
    assert record and len(json.loads(record.allocations_json)) == 2
    assert reconciliation_state(db,worker,line,payroll)["valid"]
    confirmed_page=client.get(payroll_page)
    assert confirmed_page.status_code==200,confirmed_page.text
    assert "Vínculos · Conciliada" in confirmed_page.text
    assert line.gross == 2000000 and line.net == 1820000
    assert settlement.approved_amount == 900000
    assert payroll.status == "Cerrada"
    with pytest.raises(ValueError, match="ya fue conciliada"):
        confirm_allocation(db, **args)


def test_saved_allocation_rechecks_amounts_dates_duplicates_and_json(web_case):
    db, company, worker, _, settlement = closed_worker(web_case)
    exit_record = db.get(EmployeeExit, settlement.employee_exit_id)
    exit_record.effective_date = date(2026,1,10)
    worker.termination_date = exit_record.effective_date
    db.commit()
    proposal(db,company,worker,new_admission=date(2026,1,20))
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.status="Vigente"
    new.seniority_from=new.admission_date
    worker.status="Activo"
    worker.admission_date=new.admission_date
    worker.termination_date=None
    payroll=Payroll(company_id=company.id,period="2026-01",status="Cerrada")
    db.add(payroll)
    db.flush()
    line=PayrollLine(payroll_id=payroll.id,employee_id=worker.id,gross=1000000,
        base_salary=1000000,ips_employee=90000,total_discounts=90000,net=910000,ips_base=1000000,ips_rate=9)
    db.add(line)
    db.flush()
    rows=[dict(employment_period_id=p.id,gross=500000,ips_employee=45000,total_discounts=45000,net=455000) for p in (old,new)]
    record=confirm_allocation(db,employee_id=worker.id,allowed_company_ids=[company.id],
        payroll_line_id=line.id,allocations=rows,reason="Recibos originales verificados",actor="qa@example.invalid")
    db.commit()
    original=record.allocations_json
    snapshot=record.snapshot_json
    assert reconciliation_state(db,worker,line,payroll)["valid"]
    valid=json.loads(original)
    for corrupted in ("{", "null", json.dumps(valid+[valid[0]]),
        json.dumps([valid[0]|{"gross":600000,"net":555000},valid[1]]),
        json.dumps([valid[0]|{"ips_employee":True},valid[1]]),
        json.dumps([valid[0]|{"start":"2026-01-02"},valid[1]])):
        record.allocations_json=corrupted
        state=reconciliation_state(db,worker,line,payroll)
        assert state["confirmed"] and not state["valid"] and not state["can_confirm"]
        assert state["errors"] and state["allocations"]==[]
    record.allocations_json=original
    record.snapshot_json="null"
    assert not reconciliation_state(db,worker,line,payroll)["valid"]
    record.snapshot_json=snapshot
    payroll.status="Borrador"
    assert not reconciliation_state(db,worker,line,payroll)["valid"]
    payroll.status="Cerrada"
    assert reconciliation_state(db,worker,line,payroll)["valid"]
    assert line.net==910000 and settlement.approved_amount==900000
    db.rollback()


def test_verified_mixed_payroll_closes_with_immutable_source_distribution(web_case):
    from app.models import CalculationRecord, PayrollComplianceDetail
    from app.mixed_payroll_draft import verified_mixed_values
    from tests.test_mixed_payroll_sources import receipt
    client,*_=web_case
    db,company,worker,_,settlement=closed_worker(web_case)
    exit_record=db.get(EmployeeExit,settlement.employee_exit_id)
    exit_record.effective_date=date(2026,1,10)
    worker.termination_date=exit_record.effective_date
    db.commit()
    proposal(db,company,worker,new_admission=date(2026,1,20))
    db.commit()
    old,new=periods_for_employee(db,worker.id)
    new.status="Vigente"
    new.seniority_from=new.admission_date
    worker.status="Activo"
    worker.admission_date=new.admission_date
    worker.termination_date=None
    worker.ips_contributor=True
    for link in (old,new):
        sample=receipt(link,1)
        db.add(CalculationRecord(company_id=company.id,employee_id=worker.id,
            calculation_type="suite_salary",reference_period="2026-01",source="Centro laboral",
            status="Aprobado",amount=sample.amount,input_json=sample.input_json,result_json=sample.result_json))
    db.commit()
    values,detail,rows,signature=verified_mixed_values(db,worker,[old,new],date(2026,1,1),date(2026,1,31))
    response=client.post("/app/payrolls",data=dict(csrf_token=token(client,"/app/payrolls"),
        company_id=str(company.id),period="2026-01"),follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    p=db.scalar(select(Payroll).where(Payroll.company_id==company.id,Payroll.period=="2026-01"))
    line=db.scalar(select(PayrollLine).where(PayrollLine.payroll_id==p.id,PayrollLine.employee_id==worker.id))
    assert line.net==1820000 and line.ips_base==2000000
    stored=db.scalar(select(PayrollComplianceDetail).where(PayrollComplianceDetail.payroll_line_id==line.id))
    assert stored.days_worked==22 and stored.employer_ips==330000
    path=f"/app/payrolls/{p.id}"
    form=dict(csrf_token=token(client,path),status="Cerrada")
    assert "Lista para cierre" in client.get(path).text
    response=client.post(path+"/status",data=form,follow_redirects=False)
    assert response.status_code==303,response.text
    db.expire_all()
    assert p.status=="Cerrada" and p.total_net==1820000
    record=db.scalar(select(EmploymentPayrollReconciliation).where(EmploymentPayrollReconciliation.payroll_line_id==line.id))
    assert record and reconciliation_state(db,worker,line,p)["valid"]
    assert all(row["receipt_id"] and len(row["source_fingerprint"])==64 for row in json.loads(record.allocations_json))
    assert settlement.approved_amount==900000
    assert client.post(path+"/status",data=form,follow_redirects=False).status_code==303
