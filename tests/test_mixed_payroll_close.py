from datetime import date
import json

import pytest
from sqlalchemy import select

from app.employment_period_service import periods_for_employee
from app.models import CalculationRecord, EmployeeExit, EmploymentPayrollReconciliation, Payroll, PayrollLine, PayrollComplianceDetail, ComplianceEvent
from app.mixed_payroll_draft import mixed_line_values, is_mixed_line
from tests.test_labor_suite import web_case, token
from tests.test_employment_period_service import closed_worker, proposal
from tests.test_mixed_payroll_sources import receipt, inventory, employee, old, new


def test_line_materialization_requires_compatible_verified_receipts():
    from types import SimpleNamespace
    report=inventory(receipt(old,1),receipt(new,2))
    with pytest.raises(ValueError,match="condición IPS"):
        mixed_line_values(report,employee)
    worker=SimpleNamespace(id=employee.id,ips_contributor=True)
    values,detail,allocation=mixed_line_values(report,worker)
    assert values["gross"]==2000000 and values["net"]==1820000
    assert detail["period_start"] is None and detail["period_end"] is None
    assert detail["days_worked"]==22 and detail["hours_worked"]==176
    assert [row["receipt_id"] for row in allocation]==[1,2]
    assert is_mixed_line(SimpleNamespace(**values))


def test_generate_and_close_mixed_payroll_from_existing_receipts(web_case):
    client,*_=web_case
    db,company,worker,_,settlement=closed_worker(web_case)
    exit_record=db.get(EmployeeExit,settlement.employee_exit_id)
    exit_record.effective_date=date(2026,1,10)
    worker.termination_date=exit_record.effective_date
    db.commit()
    proposal(db,company,worker,new_admission=date(2026,1,20))
    db.commit()
    previous,current=periods_for_employee(db,worker.id)
    current.status="Vigente"
    current.seniority_from=current.admission_date
    worker.status="Activo"
    worker.admission_date=current.admission_date
    worker.termination_date=None
    worker.ips_contributor=True
    for link in (previous,current):
        raw=receipt(link,1)
        db.add(CalculationRecord(company_id=company.id,employee_id=worker.id,
            reference_period=raw.reference_period,source=raw.source,calculation_type=raw.calculation_type,
            status=raw.status,amount=raw.amount,input_json=raw.input_json,result_json=raw.result_json))
    db.commit()
    csrf=token(client,"/app/payrolls")
    response=client.post("/app/payrolls",data={"csrf_token":csrf,"company_id":str(company.id),"period":"2026-01"},follow_redirects=False)
    assert response.status_code==303,response.text[:400]
    db.expire_all()
    payroll=db.scalar(select(Payroll).where(Payroll.company_id==company.id,Payroll.period=="2026-01"))
    line=db.scalar(select(PayrollLine).where(PayrollLine.payroll_id==payroll.id,PayrollLine.employee_id==worker.id))
    detail=db.scalar(select(PayrollComplianceDetail).where(PayrollComplianceDetail.payroll_line_id==line.id))
    assert is_mixed_line(line) and line.net==1820000 and detail.days_worked==22
    assert not db.scalar(select(ComplianceEvent.id).where(ComplianceEvent.source_key==f"payroll:{payroll.id}:employee:{worker.id}:reop"))
    path=f"/app/payrolls/{payroll.id}"
    csrf=token(client,path)
    response=client.post(path+"/status",data={"csrf_token":csrf,"status":"Cerrada"},follow_redirects=False)
    assert response.status_code==303,response.text[:400]
    db.expire_all()
    assert payroll.status=="Cerrada"
    saved=db.scalar(select(EmploymentPayrollReconciliation).where(EmploymentPayrollReconciliation.payroll_line_id==line.id))
    assert saved and len(json.loads(saved.allocations_json))==2
    assert line.gross==2000000 and line.net==1820000 and settlement.approved_amount==900000
    assert client.get(path+"/recibos.pdf").status_code==409
