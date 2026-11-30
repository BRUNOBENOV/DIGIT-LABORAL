from datetime import date
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pytest

from app.models import Base, Studio, Company, Employee, CalculationRecord, Payroll, PayrollLine
from app.monthly_dashboard import build_monthly_dashboard, period_bounds

def test_monthly_coverage_deduplicates_and_excludes_foreign_workers():
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        studio=Studio(name="Test monthly")
        db.add(studio);db.flush()
        a=Company(studio_id=studio.id,legal_name="A",ruc="1")
        b=Company(studio_id=studio.id,legal_name="B",ruc="2")
        db.add_all([a,b]);db.flush()
        x=Employee(company_id=a.id,full_name="One",document_number="1",admission_date=date(2025,1,1))
        y=Employee(company_id=a.id,full_name="Two",document_number="2",admission_date=date(2025,1,1))
        z=Employee(company_id=b.id,full_name="Foreign",document_number="3",admission_date=date(2025,1,1))
        db.add_all([x,y,z]);db.flush()
        p=Payroll(company_id=a.id,period="2026-11",status="Cerrada",total_gross=100,total_net=100)
        db.add(p);db.flush()
        db.add(PayrollLine(payroll_id=p.id,employee_id=x.id,base_salary=100,gross=100,net=100))
        db.add_all([CalculationRecord(company_id=a.id,employee_id=x.id,calculation_type="suite_salary",
            reference_period="2026-11",amount=100,status="Aprobado"),
            CalculationRecord(company_id=b.id,employee_id=z.id,calculation_type="suite_salary",
            reference_period="2026-11",amount=100,status="Aprobado")])
        db.commit()
        result=build_monthly_dashboard(db,[a.id],"2026-11",date(2026,11,30),["Pendiente"])
        assert result["company_count"]==1
        assert result["totals"]["expected"]==2
        assert result["totals"]["complete"]==1
        assert result["totals"]["missing"]==1
        assert result["totals"]["progress"]==50
        assert result["pending_companies"]==1
        assert not db.dirty
        p.total_net=101
        db.commit()
        mismatched=build_monthly_dashboard(db,[a.id],"2026-11",date(2026,11,30),["Pendiente"])
        assert mismatched["totals"]["issues"]==1
        assert mismatched["critical_companies"]==1
        assert mismatched["totals"]["complete"]==1  # independent approved salary remains
        assert build_monthly_dashboard(db,[a.id],"2026-10",date(2026,11,30),["Pendiente"])["totals"]["complete"]==0
    engine.dispose()

def test_month_bounds_and_future_guard():
    assert period_bounds("2026-11",date(2026,11,15))==(date(2026,11,1),date(2026,11,15))
    with pytest.raises(ValueError):period_bounds("2026-12",date(2026,11,15))
    with pytest.raises(ValueError):period_bounds("2026-13",date(2026,11,15))
