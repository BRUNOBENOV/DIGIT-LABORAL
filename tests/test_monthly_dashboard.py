from datetime import date
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pytest

from app.models import Base, Studio, Company, Employee, CalculationRecord, Payroll, PayrollLine, EmploymentPeriod, EmploymentPayrollReconciliation
from app.monthly_dashboard import build_monthly_dashboard, period_bounds
from tests.test_labor_suite import web_case

def test_monthly_coverage_deduplicates_and_excludes_foreign_workers():
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        studio=Studio(name="Test monthly")
        db.add(studio);db.flush()
        a=Company(studio_id=studio.id,legal_name="A",ruc="1")
        b=Company(studio_id=studio.id,legal_name="B",ruc="2")
        db.add_all([a,b]);db.flush()
        x=Employee(company_id=a.id,full_name="One",document_number="1",admission_date=date(2025,1,1),ips_contributor=True)
        y=Employee(company_id=a.id,full_name="Two",document_number="2",admission_date=date(2025,1,1),ips_contributor=False)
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
        assert result["ips_expected"]==1
        assert result["salary_complete_companies"]==0
        assert result["rows"][0]["payroll_status"]=="Cerrada"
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


def test_monthly_dashboard_preserves_old_contract_and_requires_mixed_allocation():
    import json
    from app.payroll_period_reconciliation import payroll_snapshot
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        studio=Studio(name="Rehire dashboard")
        db.add(studio);db.flush()
        c=Company(studio_id=studio.id,legal_name="A",ruc="1")
        db.add(c);db.flush()
        worker=Employee(company_id=c.id,full_name="Example",document_number="1",
            admission_date=date(2026,11,20),status="Activo")
        db.add(worker);db.flush()
        old=EmploymentPeriod(employee_id=worker.id,admission_date=date(2026,9,1),
            termination_date=date(2026,11,10),status="Cerrado",position="Test",source="Test",created_by="test")
        new=EmploymentPeriod(employee_id=worker.id,admission_date=date(2026,11,20),
            status="Vigente",position="Test",source="Test",created_by="test")
        db.add_all([old,new]);db.flush()
        db.add(CalculationRecord(company_id=c.id,employee_id=worker.id,calculation_type="suite_salary",
            reference_period="2026-11",amount=91,status="Aprobado"))
        db.commit()
        def report(month):
            return build_monthly_dashboard(db,[c.id],month,date(2026,12,2),["Pendiente"])["totals"]
        assert report("2026-10")["expected"]==1
        assert report("2026-11")["mixed_pending"]==1
        assert report("2026-11")["complete"]==0
        p=Payroll(company_id=c.id,period="2026-11",status="Cerrada",total_gross=200,
            total_discounts=18,total_ips_employee=18,total_net=182)
        db.add(p);db.flush()
        line=PayrollLine(payroll_id=p.id,employee_id=worker.id,base_salary=200,gross=200,
            ips_employee=18,total_discounts=18,net=182,ips_base=200,ips_rate=9)
        db.add(line);db.commit()
        assert report("2026-11")["complete"]==0
        rows=[dict(employment_period_id=old.id,start="2026-11-01",end="2026-11-10",gross=100,ips_employee=9,total_discounts=9,net=91),
              dict(employment_period_id=new.id,start="2026-11-20",end="2026-11-30",gross=100,ips_employee=9,total_discounts=9,net=91)]
        record=EmploymentPayrollReconciliation(payroll_line_id=line.id,
            snapshot_json=json.dumps(payroll_snapshot(line,p)),allocations_json=json.dumps(rows),
            reason="Recibos comprobados",created_by="test")
        db.add(record);db.commit()
        assert report("2026-11")["complete"]==1
        assert report("2026-11")["mixed_pending"]==0
        record.allocations_json="null";db.commit()
        assert report("2026-11")["complete"]==0
        assert report("2026-11")["issues"]==1
    engine.dispose()


def test_reop_dashboard_counts_only_observed_success_and_keeps_official_separate():
    import json
    from app.models import IntegrationBatch
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        studio=Studio(name="REOP dashboard")
        db.add(studio);db.flush()
        a=Company(studio_id=studio.id,legal_name="A",ruc="1")
        b=Company(studio_id=studio.id,legal_name="B",ruc="2")
        db.add_all([a,b]);db.flush()
        def batch(document, phase=None, *, status="Generado", company=a, period="2026-11",
                  authority="REOP", batch_type="Importación de salarios", errors=0):
            payload={"reop_documents":[["100",document]]}
            if phase:
                payload["assistant_progress"]={"phase":phase,"rows":1,
                    "valid":0 if errors else 1,"errors":errors,
                    "imported":1 if phase=="imported" else 0}
            db.add(IntegrationBatch(studio_id=studio.id,company_id=company.id,
                authority=authority,batch_type=batch_type,period=period,status=status,
                item_count=1,payload_json=json.dumps(payload)))
            db.flush()
        batch("1","prevalidated")
        batch("2","attached")
        batch("3","prevalidated",errors=1)  # inconsistent, must not count
        batch("4","imported")
        batch("5",status="Aceptado")
        batch("6","prevalidated",company=b)
        batch("7","prevalidated",period="2026-10")
        batch("8","prevalidated",authority="REI")
        batch("9","prevalidated",batch_type="Otra comunicación")
        db.commit()
        def row():
            return build_monthly_dashboard(db,[a.id],"2026-11",date(2026,12,3),["Pendiente"])["rows"][0]
        result=row()
        assert result["reop_progress"]==dict(prevalidated=1,imported=1,presented=1,
            processing=1,corrections=0,pending=1)
        assert result["reop"]==1
        assert result["complete"]==0
        assert not db.dirty
        batch("1","corrections",errors=1)
        db.commit()
        assert row()["reop_progress"]["prevalidated"]==0
        assert row()["reop_progress"]["corrections"]==1
        batch("1","prevalidated")
        db.commit()
        assert row()["reop_progress"]["prevalidated"]==1
        assert row()["reop_progress"]["corrections"]==0
    engine.dispose()


def test_home_filters_operational_reop_without_hiding_ips_no_from_salary(web_case):
    from datetime import date
    from app.models import IntegrationBatch
    import json
    client, db, _, company, employee, outsider = web_case
    employee.admission_date = date(2025,1,1)
    employee.ips_contributor = False
    db.add(IntegrationBatch(studio_id=company.studio_id,company_id=company.id,authority="REOP",
        batch_type="Importación de salarios",period="2026-11",status="Generado",item_count=1,
        payload_json=json.dumps({"reop_documents":[["100","123"]],"assistant_progress":{"phase":"prevalidated","rows":1,"valid":1,"errors":0,"imported":0}})))
    db.commit()
    result=build_monthly_dashboard(db,[company.id],"2026-11",date(2026,12,3),["Pendiente"])
    assert result["totals"]["expected"]==1 and result["ips_expected"]==0
    assert result["reop_totals"]["prevalidated"]==1 and result["reop_done_companies"]==1
    assert result["rows"][0]["reop"]==0
    from app import main
    # Historical month is valid independently of the wall-clock CI date.
    if main.current_paraguay_date() >= date(2026,11,1):
        page=client.get("/app?work_period=2026-11&work_filter=reop_done")
        assert page.status_code==200,page.text
        assert "Hecho · prevalidado" in page.text
        assert "Nóminas mensuales" in page.text
        assert "0 IPS Sí de 1 esperados" in page.text
        assert "Resumen mensual" in page.text
        assert '<details class="work-reop-summary home-more">' in page.text
        assert "REOP: prevalidado" in page.text
        assert 'name="work_period"' in page.text
        assert 'name="work_filter"' in page.text
        assert 'name="work_q"' in page.text
        assert "Estado y pendientes" in page.text
        assert "Otros pendientes y actividad reciente" in page.text
        assert 'class="home-inline-actions"' in page.text


def test_dashboard_period_and_retry_recovery(web_case):
    import json
    from app.models import IntegrationBatch
    from app.monthly_dashboard import preferred_work_period, reop_salary_progress
    _, db, _, company, employee, outsider = web_case
    def add(period, progress):
        payload = {"reop_documents": [["100", "123"]]}
        if progress:
            payload["assistant_progress"] = {"phase": "prevalidated", "rows": 1,
                                             "valid": 1, "errors": 0, "imported": 0}
        db.add(IntegrationBatch(studio_id=company.studio_id, company_id=company.id,
            authority="REOP", batch_type="Importación de salarios", period=period,
            status="Generado", item_count=1, payload_json=json.dumps(payload)))
        db.flush()
    add("2026-11", True)
    add("2026-11", False)
    assert preferred_work_period(db, [company.id], date(2026, 12, 7)) == "2026-11"
    counts = reop_salary_progress(db, [company.id], "2026-11")[company.id]
    assert counts["prevalidated"] == 1 and counts["pending"] == 0
    add("2026-12", True)
    assert preferred_work_period(db, [company.id], date(2026, 12, 7)) == "2026-12"


def test_dashboard_reop_listing_counts_only_unique_eligible_workers(web_case):
    from app.models import ReopSalaryMonth
    from app.monthly_dashboard import reop_list_progress
    from collections import defaultdict
    _, db, _, company, employee, outsider = web_case
    employee.ips_contributor = True
    employee.document_number = "123456"
    eligible = defaultdict(set, {company.id: {employee.id}})
    rec = {"document": "123456", "status": "Confirmado"}
    db.add(ReopSalaryMonth(company_id=company.id, period="2026-11", payments={},
        snapshots={"100": {"records": [rec, {"document": "999", "status": "Confirmado"}]},
                   "200": {"records": [rec]}}))
    db.flush()
    counts = reop_list_progress(db, [company.id], "2026-11", eligible)[company.id]
    assert counts["observed"] == counts["confirmed"] == 1
    assert not reop_list_progress(db, [company.id], "2026-12", eligible)
    employee.ips_contributor = False
    db.flush()
    counts = reop_list_progress(db, [company.id], "2026-11", eligible)[company.id]
    assert counts["observed"] == counts["confirmed"] == 0
