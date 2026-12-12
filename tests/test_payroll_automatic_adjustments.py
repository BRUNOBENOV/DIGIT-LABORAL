from datetime import date
import json
from sqlalchemy import select

from app.models import Payroll, PayrollLine, Vacation, ComplianceEvent
from app.payroll_automatic_adjustments import marker, sync_line, vacation_discount
from app.vacation_attendance import adjust_vacation_calendar
from app.payroll_calendar import calendar_proposal
from app.calculator_routes import payroll_result
from tests.test_labor_suite import web_case, token
from tests.test_salary_novelties import add_advance


def test_collective_sync_is_automatic_idempotent_and_protects_closed_rows(web_case,monkeypatch):
    client,db,_,company,worker,_=web_case
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,12,12))
    worker.admission_date=date(2021,2,1)
    worker.payment_frequency="Mensual"
    worker.ips_contributor=True
    payroll=Payroll(company_id=company.id,period="2026-12")
    db.add(payroll)
    db.flush()
    line=PayrollLine(payroll_id=payroll.id,employee_id=worker.id,base_salary=3044000,gross=3044000,
        ips_base=3044000,ips_rate=9,ips_employee=273960,total_discounts=273960,net=2770040)
    db.add(line)
    db.flush()
    item=Vacation(employee_id=worker.id,period_year=2026,entitled_days=12,used_days=0,status="Aprobada",
        start_date=date(2026,12,21),end_date=date(2027,1,5),paid_amount=1217600,payment_date=date(2026,12,10))
    db.add(item)
    db.flush()
    snapshot=dict(vacation_id=item.id,start="2026-12-21",end="2027-01-05",
        paid_amount=1217600,payment_date="2026-12-10",allocation={"2026-12":913200,"2027-01":304400})
    db.add(ComplianceEvent(company_id=company.id,employee_id=worker.id,authority="REOP",event_type="Vacaciones",
        event_date=item.start_date,status="Borrador",source_key=f"vacation:{item.id}:reop",
        payload_json=json.dumps({"salary_payment_allocation":snapshot})))
    db.commit()
    op=add_advance(db,company,worker,amount=200000,status="Entregado",period="2026-12",day=date(2026,12,9))
    path=f"/app/payrolls/{payroll.id}"
    data={"csrf_token":token(client,path)}
    result=client.post(path+"/sync-novelties",data=data)
    assert result.status_code==200,result.text
    assert result.json()["changed"]==1,result.text
    db.expire_all()
    assert line.net==1656840
    assert line.ips_employee==273960 and line.ips_base==3044000
    assert vacation_discount(line)==913200 and line.advances==200000
    assert marker(line) is not None
    assert any(r["label"]=="Remuneración vacacional ya abonada" for r in payroll_result(payroll,line)["deductions"])
    assert client.post(path+"/sync-novelties",data=data).json()["changed"]==0
    payroll.status="Cerrada"
    db.commit()
    op.amount=300000
    db.commit()
    assert client.post(path+"/sync-novelties",data=data).json()["changed"]==0
    db.expire_all()
    assert line.net==1656840


def test_vacation_calendar_excludes_only_scheduled_days_and_unions_overlaps(web_case):
    _,db,_,company,worker,_=web_case
    for start,end,status in [(date(2026,12,21),date(2027,1,5),"Aprobada"),
                             (date(2026,12,22),date(2026,12,23),"Completada"),
                             (date(2026,12,1),date(2026,12,4),"Pendiente")]:
        db.add(Vacation(employee_id=worker.id,period_year=2026,entitled_days=12,used_days=0,
            start_date=start,end_date=end,status=status))
    db.commit()
    calendar=calendar_proposal("2026-12")
    days,hours=adjust_vacation_calendar(db,worker.id,calendar)
    assert (days,hours)==(9,72)
    assert (calendar["days"]-days,calendar["hours"]-hours,calendar["paid"])==(15,120,30)
    january=calendar_proposal("2027-01")
    assert adjust_vacation_calendar(db,worker.id,january)==(3,24)
