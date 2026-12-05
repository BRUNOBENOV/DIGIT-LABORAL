from datetime import date
import json

from app.models import (Payroll, PayrollLine, PayrollComplianceDetail, ComplianceEvent,
                        CalculationRecord, IntegrationBatch)
from tests.test_labor_suite import web_case, token


def test_delete_draft_with_complements_and_keep_individual_history(web_case):
    client, db, _, company, employee, outsider = web_case
    payroll = Payroll(company_id=company.id, period="2026-10")
    db.add(payroll); db.flush()
    line = PayrollLine(payroll_id=payroll.id, employee_id=employee.id, base_salary=100, gross=100, net=100)
    db.add(line); db.flush()
    detail = PayrollComplianceDetail(payroll_line_id=line.id, days_worked=20)
    source = f"payroll:{payroll.id}:employee:{employee.id}:reop"
    event = ComplianceEvent(company_id=company.id, employee_id=employee.id, authority="REOP",
        event_type="Liquidación salarial", event_date=date(2026,10,31), status="Borrador",
        source_key=source,payload_json=json.dumps({"payroll_id":payroll.id,"generated_automatically":True}))
    other = ComplianceEvent(company_id=company.id, employee_id=employee.id, authority="REOP",
        event_type="Liquidación salarial", event_date=date(2026,10,31),status="Borrador",source_key="independent")
    salary = CalculationRecord(company_id=company.id, employee_id=employee.id, calculation_type="suite_salary",
        reference_period="2026-10", status="Aprobado", amount=100)
    foreign = Payroll(company_id=outsider.company_id, period="2026-10")
    db.add_all([detail,event,other,salary,foreign]); db.commit()
    pid,lid,eid,oid,sid,fid=payroll.id,line.id,event.id,other.id,salary.id,foreign.id
    page = client.get("/app/payrolls")
    assert page.status_code == 200 and f'payrollDelete{pid}' in page.text
    data={"csrf_token":token(client,"/app/payrolls"),"reason":"Prueba de eliminación","confirmed":"si"}
    assert client.post(f"/app/payrolls/{fid}/delete",data=data).status_code == 404
    assert client.post(f"/app/payrolls/{pid}/delete",data={**data,"confirmed":""},follow_redirects=False).headers["location"].endswith("delete_error=confirmation")
    response=client.post(f"/app/payrolls/{pid}/delete",data=data,follow_redirects=False)
    assert response.status_code==303 and "payroll_deleted=1" in response.headers["location"]
    db.expire_all()
    assert db.get(Payroll,pid) is None and db.get(PayrollLine,lid) is None
    assert db.query(PayrollComplianceDetail).filter_by(payroll_line_id=lid).count()==0
    assert db.get(ComplianceEvent,eid) is None and db.get(ComplianceEvent,oid) is not None
    assert db.get(CalculationRecord,sid) is not None
    assert db.get(Payroll,fid) is not None
    db.add(Payroll(company_id=company.id,period="2026-10")); db.commit()


def test_delete_blocks_closed_and_batches(web_case):
    client,db,_,company,_,_=web_case
    closed=Payroll(company_id=company.id,period="2026-09",status="Cerrada")
    draft=Payroll(company_id=company.id,period="2026-10")
    db.add_all([closed,draft]);db.flush()
    db.add(IntegrationBatch(company_id=company.id,studio_id=company.studio_id,authority="REOP",
        batch_type="Importación de salarios",period="2026-10",status="Generado"))
    db.commit()
    data={"csrf_token":token(client,"/app/payrolls"),"reason":"Prueba de eliminación","confirmed":"si"}
    for payroll,code in ((closed,"state"),(draft,"external")):
        response=client.post(f"/app/payrolls/{payroll.id}/delete",data=data,follow_redirects=False)
        assert response.status_code==303 and response.headers["location"].endswith("delete_error="+code)
    db.expire_all()
    assert db.query(Payroll).count()==2


def test_closed_unpublished_payroll_delete_requires_confirmation_and_preserves_snapshot(web_case):
    from datetime import datetime, UTC
    from app.models import AuditLog
    client, db, _, company, employee, _ = web_case
    payroll = Payroll(company_id=company.id, period="2026-11", status="Cerrada",
                      closed_at=datetime.now(UTC), total_gross=100, total_net=100)
    db.add(payroll); db.flush()
    line = PayrollLine(payroll_id=payroll.id, employee_id=employee.id,
                       base_salary=100, gross=100, net=100)
    db.add(line); db.flush()
    detail = PayrollComplianceDetail(payroll_line_id=line.id, days_worked=20)
    db.add(detail); db.commit()
    pid, lid = payroll.id, line.id
    page = client.get("/app/payrolls")
    assert page.status_code == 200 and f'payrollDelete{pid}' in page.text
    data = {"csrf_token": token(client, "/app/payrolls"), "reason": "Nómina creada por error", "confirmed": "si"}
    response = client.post(f"/app/payrolls/{pid}/delete", data=data, follow_redirects=False)
    assert response.headers["location"].endswith("delete_error=unpublished")
    db.add(IntegrationBatch(company_id=company.id, studio_id=company.studio_id,
        authority="REI", batch_type="Liquidación salarial individual", period="2026-11", status="Generado"))
    db.commit()
    response = client.post(f"/app/payrolls/{pid}/delete", data=data | {"unpublished":"si"}, follow_redirects=False)
    assert response.headers["location"].endswith("delete_error=external")
    assert db.get(Payroll,pid) is not None
    batch = db.query(IntegrationBatch).filter_by(company_id=company.id,period="2026-11").one()
    db.delete(batch); db.commit()
    response = client.post(f"/app/payrolls/{pid}/delete", data=data | {"unpublished":"si"}, follow_redirects=False)
    assert response.headers["location"].endswith("payroll_deleted=1")
    db.expire_all()
    assert db.get(Payroll,pid) is None and db.get(PayrollLine,lid) is None
    audit = db.query(AuditLog).filter_by(action="respaldo_eliminacion", entity="liquidacion_mensual", entity_id=str(pid)).one()
    snapshot=json.loads(audit.detail)
    assert snapshot["payroll"]["status"]=="Cerrada"
    assert snapshot["lines"][0]["net"]==100
    assert snapshot["details"][0]["days_worked"]==20
    assert snapshot["unpublished_confirmed"] is True
