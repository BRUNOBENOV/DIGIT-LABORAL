"""Unified labor history regression tests: source isolation and no false approvals."""
from __future__ import annotations

import json
from datetime import date, datetime

from bs4 import BeautifulSoup
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.legacy_notice_import import EVENT_TYPE as NOTICE_TYPE, MARKER as NOTICE_MARKER
from app.legacy_vacation_import import EVENT_TYPE as VACATION_TYPE, MARKER as VACATION_MARKER
from app.models import (
    CalculationRecord, Company, Employee, EmployeeEvent, Studio, Vacation, HistoricalMovReconciliation,
    EmploymentPeriod, EmploymentVacationLink, EmployeeExit,
)
from app.unified_labor_history import (
    calculation_history_page, vacation_history_page,
)
from tests.test_labor_suite import web_case  # noqa: F401 — shared isolated integration fixture


def setup_records():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        Studio.__table__, Company.__table__, Employee.__table__,
        EmployeeEvent.__table__, CalculationRecord.__table__, Vacation.__table__,
        HistoricalMovReconciliation.__table__, EmployeeExit.__table__,
        EmploymentPeriod.__table__, EmploymentVacationLink.__table__,
    ])
    db = Session(engine)
    db.add_all([Studio(id=1, name="Estudio A"), Studio(id=2, name="Estudio B")])
    db.add_all([
        Company(id=11, studio_id=1, legal_name="Empresa A", ruc="111-1", legacy_code="1001"),
        Company(id=12, studio_id=2, legal_name="Empresa B", ruc="222-2", legacy_code="1002"),
    ])
    db.add_all([
        Employee(id=21, company_id=11, employee_code=1, full_name="FUNCIONARIO A",
                 document_number="900001", admission_date=date(2020, 1, 1)),
        Employee(id=22, company_id=12, employee_code=1, full_name="FUNCIONARIO B",
                 document_number="900002", admission_date=date(2020, 1, 1)),
    ])
    db.add_all([
        CalculationRecord(id=101, company_id=11, employee_id=21,
                          calculation_type="notice", reference_period="2026-01",
                          amount=330000, status="Revisar", source="Calculadora",
                          created_at=datetime(2026, 1, 3)),
        CalculationRecord(id=102, company_id=12, employee_id=22,
                          calculation_type="notice", reference_period="2026-01",
                          amount=440000, status="Aprobado", source="Calculadora",
                          created_at=datetime(2026, 1, 4)),
    ])
    notice = {
        "source": "LSPRE", "company_code": "1001", "employee_code": "101",
        "source_row": 20, "legacy_key": "notice-one", "source_hash": "a" * 64,
        "notice_date_source": "2025-03-01", "departure_date_source": "2025-04-15",
        "days": 45, "deleted_source": False,
    }
    vacation = {
        "source": "LSVAC", "company_code": "1001", "employee_code": "101",
        "source_row": 30, "legacy_key": "vacation-one", "source_hash": "b" * 64,
        "period_from": "2023-01-01", "period_to": "2023-12-31",
        "vacation_start": "2024-07-01", "vacation_end": "2024-07-12",
        "days": 12, "vacation_amount": "150000.00",
    }
    db.add_all([
        EmployeeEvent(id=201, employee_id=21, event_type=NOTICE_TYPE,
                      title="Preaviso original", detail=NOTICE_MARKER + json.dumps(notice),
                      effective_date=date(2025, 3, 1), created_by="import"),
        EmployeeEvent(id=202, employee_id=21, event_type=VACATION_TYPE,
                      title="Vacaciones original", detail=VACATION_MARKER + json.dumps(vacation),
                      effective_date=date(2024, 7, 1), created_by="import"),
        EmployeeEvent(id=203, employee_id=22, event_type=NOTICE_TYPE,
                      title="Preaviso de otra empresa", detail=NOTICE_MARKER + json.dumps(
                          {**notice, "company_code": "1002"}),
                      effective_date=date(2025, 9, 1), created_by="import"),
    ])
    db.add_all([
        Vacation(id=301, employee_id=21, period_year=2026,
                 entitled_days=18, used_days=5, status="Aprobada",
                 start_date=date(2026, 8, 1), end_date=date(2026, 8, 18)),
        Vacation(id=302, employee_id=22, period_year=2026,
                 entitled_days=12, used_days=2, status="Aprobada",
                 start_date=date(2026, 8, 3)),
    ])
    db.commit()
    return db, engine


def test_calculations_include_notices_without_creating_calculation_records():
    db, engine = setup_records()
    try:
        notice = calculation_history_page(db, {11}, tipo="notice")
        assert notice["total"] == 2
        assert [row["origin"] for row in notice["rows"]] == ["current", "imported"]
        assert notice["rows"][0]["amount"] == 330000
        legacy = notice["rows"][1]
        assert legacy["label"] == "Preaviso"
        assert legacy["status"] == "Sin conciliar"
        assert legacy["days"] == 45
        assert legacy["amount"] is None
        assert legacy["can_use_document"] is False
        assert legacy["url"] == "/app/legacy-notices/201"
        assert calculation_history_page(db, {11}, tipo="vacation")["total"] == 1
        assert calculation_history_page(db, {11})["total"] == 3
        assert calculation_history_page(db, {12}, tipo="notice")["total"] == 2
        assert calculation_history_page(db, {11}, employee_id=22)["total"] == 0
        assert calculation_history_page(db, [], tipo="notice")["total"] == 0
        assert db.query(CalculationRecord).count() == 2
    finally:
        db.close()
        engine.dispose()



def test_salary_history_projects_saved_gross_without_mutating_net_or_other_calculations():
    db, engine = setup_records()
    try:
        db.add_all([
            CalculationRecord(
                id=103, company_id=11, employee_id=21,
                calculation_type="suite_salary", reference_period="2026-10",
                result_json=json.dumps({"gross": 2638133, "net": 2400701}),
                amount=2400701, status="Aprobado", source="Centro laboral",
                created_at=datetime(2026, 10, 31),
            ),
            CalculationRecord(
                id=104, company_id=11, employee_id=21,
                calculation_type="suite_salary", reference_period="2026-11",
                result_json=json.dumps({"net": 2000000}),
                amount=2000000, status="Borrador", source="Centro laboral",
                created_at=datetime(2026, 11, 5),
            ),
        ])
        db.commit()
        history = calculation_history_page(
            db, {11}, tipo="suite_salary", include_center_calculations=True,
        )
        rows = {row["id"]: row for row in history["rows"]}
        assert rows[103]["amount"] == 2400701
        assert rows[103]["display_amount"] == 2638133
        assert rows[104]["amount"] == 2000000
        assert rows[104]["display_amount"] is None  # No inventar bruto con neto.
        assert calculation_history_page(db, {11}, tipo="notice")["rows"][0]["display_amount"] == 330000
        assert db.get(CalculationRecord, 103).amount == 2400701
    finally:
        db.close()
        engine.dispose()


def test_salary_ver_link_opens_salary_report_not_work_certificate_for_both_sources():
    db, engine = setup_records()
    try:
        db.add_all([
            CalculationRecord(
                id=103, company_id=11, employee_id=21,
                calculation_type="suite_salary", reference_period="2026-10",
                amount=3044000, status="Borrador", source="Importación Excel REOP",
                created_at=datetime(2026, 10, 31),
            ),
            CalculationRecord(
                id=104, company_id=11, employee_id=21,
                calculation_type="suite_salary", reference_period="2026-11",
                amount=3120000, status="Aprobado", source="Centro laboral",
                created_at=datetime(2026, 11, 5),
            ),
        ])
        db.commit()
        history = calculation_history_page(
            db, {11}, tipo="suite_salary", include_center_calculations=True,
        )
        assert history["total"] == 2
        urls = {row["id"]: row["url"] for row in history["rows"]}
        assert urls[103] == "/app/reports/liquidaciones-salarios/103"
        assert urls[104] == "/app/reports/liquidaciones-salarios/104"
        assert all("/certificate" not in url for url in urls.values())
    finally:
        db.close()
        engine.dispose()


def test_vacations_unify_rows_with_distinct_legal_status_and_no_fake_balances():
    db, engine = setup_records()
    try:
        result = vacation_history_page(db, {11})
        assert result["total"] == 2
        current, legacy = result["rows"]
        assert current["origin"] == "current" and current["balance"] == 13
        assert current["used_days"] == 5
        assert legacy["origin"] == "imported"
        assert legacy["days"] == 12
        assert legacy["used_days"] is None
        assert legacy["balance"] is None
        assert legacy["status"] == "Sin conciliar"
        assert legacy["amount"] == "150000.00"
        assert legacy["url"] == "/app/vacations/history/202"
        assert vacation_history_page(db, {11}, employee_id=22)["total"] == 0
        assert vacation_history_page(db, {12})["total"] == 1
        assert db.query(Vacation).count() == 2
    finally:
        db.close()
        engine.dispose()


def test_unified_pagination_keeps_all_records_and_filters():
    db, engine = setup_records()
    try:
        first = calculation_history_page(db, {11}, page=1, page_size=1)
        second = calculation_history_page(db, {11}, page=2, page_size=1)
        third = calculation_history_page(db, {11}, page=3, page_size=1)
        assert [row["id"] for row in first["rows"] + second["rows"] + third["rows"]] == [101, 201, 202]
        assert first["total"] == 3 and first["pages"] == 3
        assert first["first"] == 1 and third["last"] == 3
        assert calculation_history_page(db, {11}, page=999, page_size=1)["page"] == 3
        assert vacation_history_page(db, {11}, page=2, page_size=1)["rows"][0]["id"] == 202
        assert vacation_history_page(db, {11}, page=1, page_size=1)["pages"] == 2
    finally:
        db.close()
        engine.dispose()


def test_synthetic_route_presents_one_vacation_table_with_imported_records(web_case):
    client, db, _, company, employee, _ = web_case
    source = {
        "source": "LSVAC", "source_row": 30, "company_code": "1001",
        "employee_code": "200", "legacy_key": "abc", "source_hash": "c" * 64,
        "period_from": "2024-01-01", "period_to": "2024-12-31",
        "vacation_start": "2025-02-10", "vacation_end": "2025-02-20",
        "days": 10, "vacation_amount": "500000",
    }
    db.add(EmployeeEvent(
        employee_id=employee.id, event_type=VACATION_TYPE,
        title="Vacaciones importadas", detail=VACATION_MARKER + json.dumps(source),
        effective_date=date(2025, 2, 10), created_by="test",
    ))
    db.add(Vacation(
        employee_id=employee.id, period_year=2026,
        entitled_days=12, used_days=2, status="Aprobada",
        start_date=date(2026, 5, 1),
    ))
    db.commit()
    response = client.get("/app/vacations", params={"company_id": company.id, "employee_id": employee.id})
    assert response.status_code == 200, response.text
    page = BeautifulSoup(response.text, "html.parser")
    section = page.select_one("#vacations-records")
    assert section is not None
    assert len(section.select("tbody tr")) == 2
    assert "Registrada" in section.get_text(" ", strip=True)
    assert "Aprobada" in section.get_text(" ", strip=True)
    assert page.select_one("section[id='noticeLegacyHistory']") is None
    assert "Vacaciones migradas del sistema anterior" not in response.text
    assert "/app/vacations/history/" in response.text

    dossier = client.get("/app/employee-history", params={
        "company_id": company.id, "employee_id": employee.id,
    })
    assert dossier.status_code == 200, dossier.text
    page = BeautifulSoup(dossier.text, "html.parser")
    assert page.get_text(" ", strip=True).count("Sin conciliar") >= 1
    assert "ANTECEDENTES DEL SISTEMA ANTERIOR" not in dossier.text



def test_final_settlement_uses_one_traceability_list_without_source_banners(web_case):
    client, db, _, company, employee, _ = web_case
    source = {
        "source": "LSPRE", "source_row": 88, "company_code": "1001",
        "employee_code": "101", "legacy_key": "n88", "source_hash": "d" * 64,
        "notice_date_source": "2025-03-01", "departure_date_source": "2025-04-15",
        "days": 45, "deleted_source": False,
    }
    db.add(EmployeeEvent(
        employee_id=employee.id, event_type=NOTICE_TYPE,
        title="Preaviso registrado", detail=NOTICE_MARKER + json.dumps(source),
        effective_date=date(2025, 3, 1), created_by="test",
    ))
    db.commit()
    response = client.get("/app/liquidaciones", params={
        "tipo": "settlement", "company_id": company.id, "employee_id": employee.id,
    })
    assert response.status_code == 200, response.text
    page = BeautifulSoup(response.text, "html.parser")
    traceability = page.select_one("#labor-history")
    assert traceability is not None
    text = traceability.get_text(" ", strip=True)
    assert "Cálculos guardados" in text
    assert "Preaviso" in text
    assert "Sin conciliar" in text
    assert traceability.select_one(".dl-trace-ci").get_text(strip=True) == f"C.I. {employee.document_number}"
    assert traceability.select_one('a[href^="/app/legacy-notices/"]') is not None
    assert "Historial de preavisos DOS" not in response.text
    assert "Vacaciones históricas del sistema anterior" not in response.text


def test_employee_history_directory_pages_and_inactive_selector_are_scoped(web_case):
    from app.models import Employee
    client, db, _, company, employee, other = web_case
    for i in range(55):
        db.add(Employee(company_id=company.id, full_name=f"Persona historial {i:03d}",
                        document_number=f"880{i:05d}", employee_code=9000+i,
                        status="Desvinculado"))
    db.commit()
    response = client.get("/app/employee-history", params={"company_id":company.id,"page":2,"q":"Persona historial"})
    assert response.status_code == 200
    assert "Página 2 de 2" in response.text
    assert "Persona historial 054" in response.text
    assert "Persona historial 000" not in response.text.split('class="panel employee-history-directory"')[1]
    assert other.full_name not in response.text
    result = client.get("/api/selectors/employees",params={"company_id":company.id,"q":"9054","scope":"all"})
    assert result.status_code == 200 and len(result.json()["items"]) == 1
    assert client.get("/app/employee-history",params={"employee_id":other.id}).status_code == 404


def test_employee_history_displays_only_legajo_documents_and_registered_advances(web_case):
    from datetime import date
    from app.models import Document, LaborOperation, SalaryHistory
    client, db, _, company, employee, other = web_case
    db.add_all([
        Document(company_id=company.id,employee_id=employee.id,title="Respaldo propio",original_name="propio.pdf",stored_name="test/propio.pdf"),
        Document(company_id=other.company_id,employee_id=other.id,title="Documento ajeno",original_name="ajeno.pdf",stored_name="test/ajeno.pdf"),
        LaborOperation(company_id=company.id,employee_id=employee.id,operation_type="advance",title="Anticipo registrado QA",effective_date=date(2026,9,5),amount=150000,status="Pendiente"),
        SalaryHistory(employee_id=employee.id,previous_salary=3500000,new_salary=4000000,effective_from=date(2099,1,1)),
    ])
    db.commit()
    response=client.get("/app/employee-history",params={"employee_id":employee.id})
    assert response.status_code == 200
    assert "Respaldo propio" in response.text and "Documento ajeno" not in response.text
    assert "Anticipo registrado QA" in response.text and "Programado" in response.text
    assert 'id="eh-timeline"' in response.text and 'id="eh-docs"' in response.text
    assert "Antecedente DOS" not in response.text or "constancia de pago" in response.text
