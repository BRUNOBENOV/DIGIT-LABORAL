"""Vacaciones: filtros globales, trazabilidad legible y validaciones del registro."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from bs4 import BeautifulSoup
from sqlalchemy import select

from app.legacy_vacation_import import EVENT_TYPE, MARKER
from app.models import EmployeeEvent, Vacation
from app.unified_labor_history import vacation_history_page
from tests.test_labor_suite import token, web_case  # noqa: F401
from tests.test_unified_labor_history import setup_records

ROOT = Path(__file__).resolve().parents[1]


def test_vacation_filters_query_all_rows_before_pagination():
    db, engine = setup_records()
    try:
        assert vacation_history_page(db, {11}, source="all")["total"] == 2
        current = vacation_history_page(db, {11}, source="current")
        assert current["total"] == 1 and current["rows"][0]["id"] == 301
        historic = vacation_history_page(db, {11}, source="imported")
        assert historic["total"] == 1 and historic["rows"][0]["id"] == 202
        assert historic["rows"][0]["status"] == "Sin conciliar"
        assert historic["rows"][0]["balance"] is None
        assert vacation_history_page(db, {11}, status="Aprobada")["total"] == 1
        assert vacation_history_page(db, {11}, status="Sin conciliar")["total"] == 1
        assert vacation_history_page(db, {11}, q="FUNCIONARIO A")["total"] == 2
        assert vacation_history_page(db, {11}, q="900001")["total"] == 2
        assert vacation_history_page(db, {11}, q="2023")["rows"][0]["origin"] == "imported"
        assert vacation_history_page(db, {11}, q="2026")["rows"][0]["origin"] == "current"
        assert vacation_history_page(db, {11}, q="sin coincidencia")["total"] == 0
        assert vacation_history_page(db, {11}, q="FUNCIONARIO B")["total"] == 0
        assert vacation_history_page(db, {11}, source="imported", status="Aprobada")["total"] == 0
        assert vacation_history_page(db, {11}, sort_order="oldest")["rows"][0]["origin"] == "imported"
        assert vacation_history_page(db, {11}, page_size=1, page=2)["total"] == 2
        assert vacation_history_page(db, {11}, page_size=1, page=2)["rows"][0]["id"] == 202
        assert current["rows"][0]["url"] == "/app/vacations/301"
    finally:
        db.close()
        engine.dispose()


def test_vacation_workspace_has_one_search_controls_and_clear_origin_badges(web_case):
    client, db, _, company, employee, _ = web_case
    history = {
        "source": "LSVAC", "source_row": 12, "company_code": "1", "employee_code": "200",
        "legacy_key": "vac-workspace", "source_hash": "f" * 64,
        "period_from": "2023-01-01", "period_to": "2023-12-31",
        "vacation_start": "2024-08-01", "vacation_end": "2024-08-12",
        "days": 12, "vacation_amount": "500000",
    }
    db.add(EmployeeEvent(
        employee_id=employee.id, event_type=EVENT_TYPE, title="Vacaciones históricas",
        detail=MARKER + json.dumps(history), effective_date=date(2024, 8, 1),
        created_by="test",
    ))
    db.add(Vacation(
        employee_id=employee.id, period_year=2026, entitled_days=18,
        used_days=5, status="Aprobada", start_date=date(2026, 8, 1),
        end_date=date(2026, 8, 18),
    ))
    db.commit()
    params = {"company_id": company.id, "employee_id": employee.id}
    page = client.get("/app/vacations", params=params)
    assert page.status_code == 200
    soup = BeautifulSoup(page.text, "html.parser")
    section = soup.select_one("#vacations-records")
    assert section is not None and section.has_attr("data-server-search")
    assert len(section.select("tbody tr")) == 2
    assert len(soup.select("#vacationFilters input[name=q]")) == 1
    assert section.select_one("table[data-ui-no-enhance]") is not None
    assert "Registro histórico" not in section.get_text(" ", strip=True)
    assert "Registro actual" not in section.get_text(" ", strip=True)
    assert "Registrada" in section.get_text(" ", strip=True)
    assert "Período devengado" in section.get_text(" ", strip=True)
    assert "/app/vacations/history/" in page.text
    assert "Ver detalle" in page.text
    assert "Tipo de registro" not in section.get_text(" ", strip=True)
    assert "vacations-workspace-2693.css" in page.text
    assert "vacations-workspace-2693.js" in page.text

    for source, wanted in (("current", "Aprobada"), ("imported", "Registrada")):
        filtered = client.get("/app/vacations", params={**params, "source": source})
        markup = BeautifulSoup(filtered.text, "html.parser")
        assert len(markup.select("#vacations-records tbody tr")) == 1
        assert wanted in markup.select_one("#vacations-records").get_text(" ", strip=True)

    by_year = client.get("/app/vacations", params={**params, "q": "2023"})
    assert by_year.status_code == 200
    assert len(BeautifulSoup(by_year.text, "html.parser").select("#vacations-records tbody tr")) == 1
    by_status = client.get("/app/vacations", params={**params, "status": "Sin conciliar"})
    assert by_status.status_code == 200
    assert len(BeautifulSoup(by_status.text, "html.parser").select("#vacations-records tbody tr")) == 1

    assert client.get("/app/vacations", params={**params, "source": "invalid"}).status_code == 422
    assert client.get("/app/vacations", params={**params, "page_size": 500}).status_code == 422


def test_vacation_current_detail_restricted_to_visible_worker(web_case):
    client, db, _, company, employee, _ = web_case
    item = Vacation(
        employee_id=employee.id, period_year=2026,
        entitled_days=18, used_days=5,
        start_date=date(2026, 8, 1), end_date=date(2026, 8, 18),
        status="Aprobada", notes="Movimiento sintético autorizado",
    )
    db.add(item)
    db.commit()
    detail = client.get(f"/app/vacations/{item.id}")
    assert detail.status_code == 200
    assert "Movimiento sintético autorizado" in detail.text
    assert "13" in detail.text
    assert f"/app/vacations?company_id={company.id}" in detail.text
    assert client.get("/app/vacations/999999999").status_code == 404


def test_vacation_create_checks_dates_days_and_redirects_to_detail(web_case):
    client, db, _, company, employee, _ = web_case
    employee.admission_date = date(2020, 1, 1)
    db.commit()
    csrf = token(client, "/app/vacations")
    data = {
        "csrf_token": csrf, "employee_id": str(employee.id), "period_year": "2026",
        "entitled_days": "18", "used_days": "5", "status": "Completada",
        "start_date": "2026-08-01", "end_date": "2026-08-18",
        "notes": "Cargado con respaldo sintético",
        "paid_amount": "1217600", "payment_date": "2026-07-31",
    }
    # El flujo profesional v24 devuelve al formulario con el error, en vez
    # de mostrar una página HTTP 422; no debe guardar el movimiento inválido.
    for bad in (
        {**data, "used_days": "20"},
        {**data, "start_date": "2026-08-25"},
        {**data, "entitled_days": "-5"},
        {**data, "status": "Desconocido"},
        {**data, "status": "Pendiente"},  # Días usados sin estado Completada.
    ):
        invalid = client.post("/app/vacations", data=bad, follow_redirects=False)
        assert invalid.status_code == 303
        assert "form_error=" in invalid.headers["location"]
        assert db.scalars(select(Vacation).where(Vacation.employee_id == employee.id)).all() == []
    response = client.post("/app/vacations", data=data, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/app/vacations/")
    target = client.get(response.headers["location"])
    assert target.status_code == 200
    assert "Movimiento sintético" not in target.text
    assert "Cargado con respaldo sintético" in target.text
    db.expire_all()
    saved = db.scalar(select(Vacation).where(Vacation.employee_id == employee.id))
    assert saved.paid_amount == 1217600
    assert saved.payment_date == date(2026, 7, 31)
    duplicate = client.post("/app/vacations", data=data, follow_redirects=False)
    assert duplicate.status_code == 303
    assert "form_error=" in duplicate.headers["location"]


def test_other_table_filters_remain_intact_and_vacation_filters_not_duplicated():
    html = (ROOT / "app/templates/vacations.html").read_text(encoding="utf-8")
    experience_js = (ROOT / "app/static/experience.js").read_text(encoding="utf-8")
    ui_js = (ROOT / "app/static/ui-system-264.js").read_text(encoding="utf-8")
    assert 'data-server-search' in html
    assert 'data-ui-no-enhance' in html
    assert 'panel.hasAttribute("data-server-search")' in experience_js
    assert 'table:not([data-ui-no-enhance])' in ui_js
    assert 'name="q"' in html


def test_vacation_periods_unify_exact_duplicate_with_original_support(web_case):
    client, db, _, company, employee, _ = web_case
    employee.admission_date = date(2020, 7, 19)
    source = {"source":"LSVAC","source_row":1,"company_code":"1","employee_code":"200",
              "legacy_key":"matching-vac","source_hash":"a"*64,
              "period_from":"2025-07-19","period_to":"2026-07-19",
              "vacation_start":"2026-10-26","vacation_end":"2026-11-07",
              "days":12,"vacation_amount":"1404923.08"}
    event = EmployeeEvent(employee_id=employee.id,event_type=EVENT_TYPE,title="Vacaciones",
        detail=MARKER+json.dumps(source),effective_date=date(2026,10,26),created_by="test")
    item=Vacation(employee_id=employee.id,period_year=2026,entitled_days=12,used_days=12,
        status="Completada",start_date=date(2026,10,26),end_date=date(2026,11,7))
    db.add_all([event,item]);db.commit()
    scope={"company_id":company.id,"employee_id":employee.id}
    result=vacation_history_page(db,{company.id},**scope)
    assert result["total"]==1
    row=result["rows"][0]
    assert row["period_from"]==date(2025,7,19)
    assert row["period_to"]==date(2026,7,19)
    assert row["support_url"]==f"/app/vacations/history/{event.id}"
    assert vacation_history_page(db,{company.id},q=employee.full_name,**scope)["total"]==1
    page=client.get("/app/vacations",params=scope)
    assert page.status_code==200
    markup=BeautifulSoup(page.text,"html.parser").select_one("#vacations-records")
    assert "19/07/2025" in markup.text and "19/07/2026" in markup.text
    assert "26/10/2026" in markup.text and "07/11/2026" in markup.text
    assert "Ver respaldo" in markup.text
    assert db.get(EmployeeEvent,event.id) is not None
    # Do not collapse if days differ.
    item.used_days=11;db.commit()
    assert vacation_history_page(db,{company.id},**scope)["total"]==2


def test_cancel_unused_vacation_from_page_preserves_audit_and_reop(web_case):
    from app.models import ComplianceEvent, AuditLog
    client, db, _, company, worker, other = web_case
    item=Vacation(employee_id=worker.id,period_year=2026,entitled_days=12,used_days=0,status="Pendiente")
    db.add(item)
    db.flush()
    record_id=item.id
    event=ComplianceEvent(company_id=company.id,employee_id=worker.id,authority="REOP",event_type="Vacaciones",
        event_date=date(2026,12,21),status="Borrador",source_key=f"vacation:{item.id}:reop")
    paid=Vacation(employee_id=worker.id,period_year=2025,entitled_days=12,used_days=0,status="Aprobada",
        paid_amount=1000000,payment_date=date(2026,10,1),start_date=date(2026,12,21),end_date=date(2027,1,5))
    foreign=Vacation(employee_id=other.id,period_year=2026,entitled_days=12,used_days=0,status="Pendiente")
    db.add_all([event,paid,foreign])
    db.commit()
    params={"company_id":company.id,"employee_id":worker.id}
    page=client.get("/app/vacations",params=params)
    assert page.status_code==200
    assert f'/app/vacations/{record_id}#vacation-remove' in page.text
    route=f"/app/vacations/{record_id}/cancel"
    detail=client.get(f"/app/vacations/{record_id}")
    assert BeautifulSoup(detail.text,"html.parser").select_one(f'form[action="{route}"]')
    csrf=token(client,"/app/vacations")
    assert client.post(f"/app/vacations/{foreign.id}/cancel",data={"csrf_token":csrf}).status_code==404
    assert client.post(f"/app/vacations/{paid.id}/cancel",data={"csrf_token":csrf}).status_code==409
    result=client.post(route,data={"csrf_token":csrf},follow_redirects=False)
    assert result.status_code==303,result.text
    db.expire_all()
    assert db.get(Vacation,record_id).status=="Cancelada"
    assert db.get(ComplianceEvent,event.id).status=="Anulado"
    assert db.scalar(select(AuditLog).where(AuditLog.entity=="vacaciones",AuditLog.entity_id==str(record_id),AuditLog.action=="cancelar"))
    active=client.get("/app/vacations",params=params)
    assert f'/app/vacations/{record_id}"' not in active.text
    cancelled=client.get("/app/vacations",params=params|{"status":"Cancelada"})
    assert f'/app/vacations/{record_id}"' in cancelled.text
    assert client.post(route,data={"csrf_token":csrf}).status_code==409


def test_used_days_auto_recomputed_on_save(web_case, monkeypatch):
    client, db, _, company, worker, _ = web_case
    worker.admission_date=date(2021,2,1)
    db.commit()
    monkeypatch.setattr("app.ux_v24.current_paraguay_date",lambda:date(2026,12,11))
    csrf=token(client,"/app/vacations")
    data={"csrf_token":csrf,"employee_id":str(worker.id),"period_year":"2026",
          "entitled_days":"12","used_days":"0","used_days_auto":"on",
          "start_date":"2026-07-06","end_date":"2026-07-18","status":"Completada"}
    response=client.post("/app/vacations",data=data,follow_redirects=False)
    assert response.status_code==303,response.text
    assert "form_error" not in response.headers["location"]
    db.expire_all()
    item=db.scalar(select(Vacation).where(Vacation.employee_id==worker.id))
    assert item.used_days==12 and item.entitled_days==12
    future=client.post("/app/vacations",data=data|{"start_date":"2026-12-21","end_date":"2027-01-05"},follow_redirects=False)
    assert "form_error" in future.headers["location"]
    assert len(db.scalars(select(Vacation).where(Vacation.employee_id==worker.id)).all())==1
