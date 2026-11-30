from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.integrity_audit import payroll_issues, scan_company
from app.models import Base, Studio, Company, Employee, Payroll, PayrollLine


def line(**kw):
    return SimpleNamespace(**dict(dict(base_salary=1000,overtime=100,commissions=0,bonuses=0,other_income=0,
        gross=1100,ips_employee=99,absences_discount=0,advances=0,other_discount=0,total_discounts=99,
        net=1001,ips_base=1100,ips_rate=Decimal("9"),ips_basis_note="",other_discount_note=""),**kw))


def test_payroll_checks_persisted_base_not_assumed_general_rate():
    assert payroll_issues(line()) == []
    assert payroll_issues(line(ips_base=1000,ips_employee=90,total_discounts=90,net=1010,
                               ips_basis_note="Base documentada")) == []
    codes={item[1] for item in payroll_issues(line(gross=1200,ips_employee=90,net=1000))}
    assert {"PAY_GROSS","PAY_NET","IPS_AMOUNT"} <= codes


def test_scan_is_company_scoped_and_never_modifies_records():
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        studio=Studio(name="Audit QA")
        db.add(studio);db.flush()
        a=Company(studio_id=studio.id,legal_name="A",ruc="1")
        b=Company(studio_id=studio.id,legal_name="B",ruc="2")
        db.add_all([a,b]);db.flush()
        x=Employee(company_id=a.id,full_name="Visible",document_number="123456",admission_date=date(2020,1,1),base_salary=1000)
        y=Employee(company_id=b.id,full_name="Foreign",document_number="123456",admission_date=date(2020,1,1),base_salary=0)
        db.add_all([x,y]);db.flush()
        p=Payroll(company_id=a.id,period="2026-10",status="Cerrada",total_gross=1200)
        db.add(p);db.flush()
        l=PayrollLine(payroll_id=p.id,employee_id=x.id,base_salary=1000,gross=1200,net=1000)
        db.add(l);db.commit()
        report=scan_company(db,a.id,"2026-10",date(2026,11,30))
        assert report["coverage"]["employees"]==1
        assert report["coverage"]["payroll"]==1
        assert "PAY_GROSS" in {r["code"] for r in report["findings"]}
        assert not any("Foreign" in r["label"] for r in report["findings"])
        assert not db.dirty and not db.new and not db.deleted
        assert l.gross==1200
        assert scan_company(db,a.id,"2026-09",date(2026,11,30))["coverage"]["payroll"]==0
    engine.dispose()
