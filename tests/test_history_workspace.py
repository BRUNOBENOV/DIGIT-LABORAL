from datetime import date, datetime
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.models import Base, Studio, Company, Employee, CalculationRecord
from app.unified_labor_history import calculation_history_page, history_filter_params


def test_history_filters_run_before_pagination_and_respect_company_scope():
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        studio=Studio(name="History test")
        db.add(studio);db.flush()
        a=Company(studio_id=studio.id,legal_name="Empresa A",ruc="1")
        b=Company(studio_id=studio.id,legal_name="Empresa B",ruc="2")
        db.add_all([a,b]);db.flush()
        x=Employee(company_id=a.id,full_name="Persona Uno",document_number="123456",employee_code=100,admission_date=date(2020,1,1))
        y=Employee(company_id=b.id,full_name="Persona Uno",document_number="123456",admission_date=date(2020,1,1))
        db.add_all([x,y]);db.flush()
        for i in range(45):
            db.add(CalculationRecord(company_id=a.id,employee_id=x.id,calculation_type="notice",
                reference_period="2026-11",created_at=datetime(2026,11,1),status="Revisar",amount=i))
        approved=CalculationRecord(company_id=a.id,employee_id=x.id,calculation_type="notice",
                reference_period="2025-01",created_at=datetime(2025,1,1),status="Aprobado",amount=77)
        deleted=CalculationRecord(company_id=a.id,employee_id=x.id,calculation_type="notice",
                reference_period="2024-01",created_at=datetime(2024,1,1),status="Anulado",amount=88)
        foreign=CalculationRecord(company_id=b.id,employee_id=y.id,calculation_type="notice",
                reference_period="2025-01",created_at=datetime(2025,1,1),status="Aprobado",amount=99)
        db.add_all([approved,deleted,foreign]);db.commit()
        def lookup(**kw):return calculation_history_page(db,[a.id],tipo="notice",page_size=10,**kw)
        assert lookup()["total"]==46
        assert lookup(history_q="123456",history_status="Aprobado")["rows"][0]["id"]==approved.id
        assert lookup(history_q="Empresa A",history_month="2025-01")["total"]==1
        assert lookup(history_q="100",history_order="oldest")["rows"][0]["id"]==approved.id
        assert lookup(history_status="Anulado")["rows"][0]["id"]==deleted.id
        assert lookup(history_source="imported")["total"]==0
        assert lookup(history_q="%")["total"]==0
        assert not db.dirty
    engine.dispose()


def test_history_filter_normalization():
    f=history_filter_params({"history_q":" x "*100,"history_month":"2026-99","history_source":"bad","history_order":"bad"})
    assert len(f["history_q"])==120 and f["history_month"]==""
    assert f["history_source"]=="all" and f["history_order"]=="recent"


from tests.test_labor_suite import web_case


def test_history_filters_render_and_keep_scope_in_three_views(web_case):
    client,db,_,company,employee,other=web_case
    saved=CalculationRecord(company_id=company.id,employee_id=employee.id,
        calculation_type="notice",source="Calculadora",reference_period="2026-11",status="Revisar",amount=100)
    db.add(saved);db.commit()
    for url in (
        f"/app/calculations?tipo=notice&company_id={company.id}&employee_id={employee.id}&history_q=1000001&history_source=current",
        f"/app/liquidaciones?tipo=settlement&company_id={company.id}&employee_id={employee.id}&history_q=1000001&history_source=current",
        f"/app/employee-history?company_id={company.id}&employee_id={employee.id}&history_q=1000001&history_source=current",
    ):
        response=client.get(url)
        assert response.status_code==200,response.text
        assert 'name="history_q" value="1000001"' in response.text
        assert "1 registros encontrados" in response.text
        assert "Persona ajena" not in response.text
