from datetime import date, timedelta
from io import BytesIO
import json

from bs4 import BeautifulSoup
from openpyxl import load_workbook
import pytest
from sqlalchemy import select

from app import main as core
from app.compliance_deadlines import SETTLEMENT, deadline, projected
from app.compliance_forms import ESTABLISHMENTS, SCHEMAS
from app.compliance_service import REOP_EVENT_TYPES
from app.labor_alerts import COMPLIANCE, labor_alerts
from app.models import Branch, BranchComplianceProfile, ComplianceEvent, IntegrationBatch
from app.storage_service import LocalStorage
from tests.test_labor_suite import token, web_case

CENTER = "/app/compliance"


@pytest.mark.parametrize("kind,start,number,expected", [
    ("Accidente laboral", "2026-12-03", "", "2026-12-11"),
    ("Accidente laboral", "2026-12-04", "", "2027-01-07"),
    ("Accidente laboral", "2026-12-14", "", "2027-01-07"),
    ("Accidente laboral", "2026-12-15", "", "2026-12-23"),
    ("Guardería", "2026-12-21", "", "2027-02-03"),
    ("Aguinaldo", "2026-12-31", "", "2027-01-15"),
    ("Liquidación salarial", "2026-11-30", "123.450", "2027-01-15"),
    (SETTLEMENT, "2026-11-30", "123459", "2027-01-28"),
    ("Liquidación salarial", "2026-10-31", "123450", "2027-01-07"),
])
def test_mtess_days_cutoffs_and_explicit_override(kind, start, number, expected):
    day = date.fromisoformat(start)
    assert deadline("REOP", kind, day, patronal=number).due == date.fromisoformat(expected)
    manual = day + timedelta(days=2)
    assert deadline("REOP", kind, day, manual, number).due == manual


def test_unknown_dates_and_ips_plans_are_not_assumed():
    day = date(2026, 12, 23)
    assert not deadline("REOP", "Entrada", date(2018, 1, 1)).due
    assert not deadline("REOP", "Liquidación salarial", day, patronal="sin número").due
    assert not deadline("REOP", "Enfermedad profesional", day).due
    assert not deadline("REI", "Entrada", day).due
    assert not deadline("REI", "Declaración salarial", day).due
    assert deadline("REI", "Entrada", day, fields={"zona": "Urbana"}).due == date(2026, 12, 29)
    assert deadline("REI", "Salida", day, fields={"zona": "Rural"}).due == date(2027, 1, 8)
    assert deadline("REI", "Aportes", day, fields={"planilla": "0003 a 0005"}).due == date(2027, 1, 20)


def test_all_communications_can_be_prepared_validated_and_exported(web_case, tmp_path, monkeypatch):
    client, db, _, company, employee, other = web_case
    monkeypatch.setattr(core, "storage", LocalStorage(tmp_path / "files"))
    company.mtess_employer_number, company.ips_employer_number = "100001", "0001"
    db.commit()
    assert {"Apercibimiento", "Abandono", "Guardería", "Sala de lactancia",
            "Enfermedad profesional", SETTLEMENT} <= REOP_EVENT_TYPES
    assert len(REOP_EVENT_TYPES) == 17
    csrf = token(client)
    for portal, schema in SCHEMAS.items():
        fields = dict(company_id=company.id, authority=portal, csrf_token=csrf)
        page = BeautifulSoup(client.get(CENTER, params={"company_id": company.id, "authority": portal}).text, "html.parser")
        assert {t.text for t in page.select("[data-event-type-select] option")} == set(schema)
        for kind, keys in schema.items():
            worker = {} if kind in ESTABLISHMENTS else {"employee_id": employee.id}
            params = dict(**fields, **worker, event_type=kind, event_date="2026-12-23", detail="Hecho simulado",
                          notes="NO COPIAR EN EXCEL")
            if kind == "Declaración salarial":
                params["due_date"] = "2027-01-08"
            for key, _, widget in keys:
                params["cf_" + key] = widget[0] if isinstance(widget, list) else {
                    "date": "2026-12-23", "time": "13:01", "number": "5500000", "text": "QA",
                }[widget]
            r = client.post(CENTER + "/events", data=params, follow_redirects=False)
            assert r.status_code == 303, (kind, r.text[:120])
            event = db.scalar(select(ComplianceEvent).where(ComplianceEvent.event_type == kind, ComplianceEvent.authority == portal))
            assert event.status == "Borrador"
            assert (event.employee_id is None) == (kind in ESTABLISHMENTS)
            assert client.post(f"{CENTER}/events/{event.id}/status", data={
                "csrf_token": csrf, "status": "Validado"
            }, follow_redirects=False).status_code == 303
        out = client.post(CENTER + "/export/events.xlsx", data=fields, follow_redirects=False)
        assert out.status_code == 303
        batch = db.scalar(select(IntegrationBatch).where(IntegrationBatch.authority == portal))
        book = load_workbook(BytesIO(batch.file_bytes), read_only=True)
        values = list(book.active.values)
        assert len(values) == 1 + len(schema)
        assert "NO COPIAR" not in str(values)
        for row in values[1:]:
            assert row[12]
            if row[4] == "Enfermedad profesional":
                assert row[8] is None and "Hecho simulado" not in row[10]
            else:
                assert row[8]
        book.close()


def test_incomplete_and_unrelated_communications_never_validate_or_export(web_case):
    client, db, _, company, employee, other = web_case
    csrf = token(client)
    company.mtess_employer_number = "12345"
    db.commit()
    data = dict(company_id=company.id, csrf_token=csrf, authority="REOP", event_date="2026-12-23")
    add = CENTER + "/events"
    assert client.post(add, data={**data, "event_type":"Accidente laboral"}).status_code == 422
    assert client.post(add, data={**data, "event_type":"Abandono", "employee_id":other.id}).status_code == 400
    assert client.post(add, data={**data, "event_type":"Guardería", "employee_id":employee.id}).status_code == 422
    assert client.post(add, data={**data, "event_type":"Abandono", "employee_id":employee.id,
                                  "cf_ultimo_dia":"2026-12-25"}).status_code == 422
    damaged = ComplianceEvent(company_id=company.id, authority="REOP", event_type="Accidente laboral",
                              event_date=date(2026,12,23), status="Borrador")
    db.add(damaged)
    db.commit()
    url = f"{add}/{damaged.id}"
    validate = dict(csrf_token=csrf, status="Validado")
    assert client.post(url+"/status", data=validate).status_code == 409
    assert client.post(url+"/details", data={"csrf_token":csrf,"employee_id":other.id}).status_code == 422
    assert client.post(url+"/details", data={"csrf_token":csrf,"employee_id":employee.id,
                                               "detail":"Hecho"}, follow_redirects=False).status_code == 303
    assert client.post(url+"/status", data=validate).status_code == 409
    damaged.status = "Validado"
    db.commit()
    assert client.post(CENTER+"/export/events.xlsx", data=data).status_code == 409
    assert db.scalar(select(IntegrationBatch)) is None
    assert client.post(url+"/status", data=dict(csrf_token=csrf,status="Presentado",external_reference="X")).status_code == 409


def test_old_drafts_project_without_overwriting_and_ring_for_missing_dates(web_case, monkeypatch):
    client, db, box, company, employee, other = web_case
    today = date(2027,1,21)
    monkeypatch.setattr(core,"current_paraguay_date",lambda: today)
    company.mtess_employer_number = "123450"
    branch = Branch(company_id=company.id, name="Sucursal")
    db.add(branch)
    db.flush()
    employee.branch_id = branch.id
    db.add(BranchComplianceProfile(branch_id=branch.id, mtess_employer_number="123459"))
    def make(kind, portal, co, worker):
        return ComplianceEvent(company_id=co,employee_id=worker,authority=portal,event_type=kind,
                               event_date=date(2026,11,30),status="Borrador")
    salary=make("Liquidación salarial","REOP",company.id,employee.id)
    unknown=make("Declaración salarial","REI",company.id,employee.id)
    db.add_all([salary,unknown,make("Entrada","REI",other.company_id,other.id)])
    db.commit()
    alerts=[a for a in labor_alerts(db,company.studio_id,today) if a.kind == COMPLIANCE]
    assert len(alerts)==2
    assert {a.due for a in alerts} == {date(2027,1,28),None}
    assert all(client.get(a.url).status_code==200 for a in alerts)
    assert client.get("/app/notifications?topic=comunicaciones").status_code==200
    response=client.get(CENTER,params={"company_id":company.id,"status":"Revisar fecha"})
    html=BeautifulSoup(response.text,"html.parser")
    assert [e.get("id") for e in html.select(".compliance-event-table tbody tr")]==[f"comunicacion-{unknown.id}"]
    assert "Empresa ajena" not in client.get(CENTER).text
    db.refresh(salary)
    assert salary.due_date is None and json.loads(salary.payload_json) == {}
    estimates=dict((r.id,d.due) for r,d in projected(db,ComplianceEvent.company_id==company.id))
    assert estimates[salary.id] == date(2027,1,28)
    params=dict(company_id=company.id,authority="REOP",event_type=salary.event_type,
                employee_id=employee.id,event_date="2026-11-30")
    assert client.get(CENTER+"/deadline",params=params).json()["date"]=="28/01/2027"
    assert client.get(CENTER+"/deadline",params={**params, "employee_id":other.id}).status_code==404


def test_group_date_preserves_manual_dates_and_rejects_changes(web_case):
    client,db,box,company,employee,other = web_case
    first = date(2026,11,30)
    due = date(2026,12,12)
    def draft(day=first, manual=None):
        return ComplianceEvent(company_id=company.id,employee_id=employee.id,authority="REI",
                               event_type="Declaración salarial",event_date=day,due_date=manual)
    rows=[draft(),draft(),draft(manual=due),draft(first-timedelta(days=31))]
    db.add_all(rows)
    db.commit()
    page = BeautifulSoup(client.get(CENTER,params=dict(company_id=company.id)).text,"html.parser")
    route = CENTER + "/rei-deadline"
    group = page.select_one(f'form[action="{route}"]')
    fields = {i["name"]:i["value"] for i in group.select('input[type=hidden]')}
    assert fields["expected_ids"] == f"{rows[0].id},{rows[1].id}"
    fields["due_date"] = "2026-12-10"
    assert client.post(route,data=fields).status_code == 422
    fields["confirm"]="yes"
    assert client.post(route,data={**fields,"company_id":other.company_id}).status_code == 404
    assert client.post(route,data={**fields,"expected_ids":"1"}).status_code == 409
    box["user"].role = "auxiliar"
    assert client.post(route,data=fields).status_code == 403
    box["user"].role = "contador"
    assert client.post(route,data=fields,follow_redirects=False).status_code == 303
    assert client.post(route,data=fields).status_code == 409
    db.expire_all()
    assert [e.due_date for e in rows]==[date(2026,12,10),date(2026,12,10),due,None]


def test_portal_shortcuts_cover_existing_forms_and_only_open_drafts(web_case):
    client, db, box, company, employee, other = web_case
    params = {"company_id": company.id, "authority": "REI"}
    page = BeautifulSoup(client.get(CENTER, params=params).text, "html.parser")
    reop = page.select_one(".compliance-channel-reop")
    assert [item["data-category"] for item in reop.select("[data-category]:not(.dl-movement)")] == [
        "sanciones", "accidentes", "abandono", "ausencias", "permisos", "preavisos", "vacaciones",
        "enfermedades", "aguinaldo", "guarderias", "lactancia", "salario", "liquidacion-final",
    ]
    assert [a["data-prepare"] for a in reop.select(".dl-choices a")] == [
        "Amonestación", "Apercibimiento", "Suspensión"
    ]
    assert len(page.select(".dl-portals .dl-prepare-files a")) == 4
    for system, schema in SCHEMAS.items():
        links = page.select(f'[data-portal="{system}"]')
        assert sorted(a["data-prepare"] for a in links) == sorted(schema)
        for link in links:
            kind = link["data-prepare"]
            target = BeautifulSoup(client.get(link["href"]).text, "html.parser")
            form = target.select_one("#nueva-comunicacion[open] form[data-communication]")
            assert form.select_one('[name="company_id"]')["value"] == str(company.id)
            assert form.select_one("[data-authority-select] [selected]").text == system
            assert form.select_one("[data-event-type-select] [selected]").text == kind
            assert form.select_one('[name="employee_id"]').has_attr("disabled") == (kind in ESTABLISHMENTS)
            assert [node["name"] for node in form.select("[data-specific] [name]")] == [
                "cf_" + field[0] for field in schema[kind]
            ]
    assert db.scalar(select(ComplianceEvent)) is None
    invalid = client.get(CENTER, params={**params, "prepare": "Guardería"})
    assert not BeautifulSoup(invalid.text, "html.parser").select("#nueva-comunicacion[open]")
    assert client.get(CENTER, params={**params, "prepare": "Entrada", "company_id": other.company_id}).status_code == 404


def test_category_pending_counts_and_paging_are_scoped_to_company_portal_and_status(web_case):
    client, db, _, company, employee, other = web_case

    def event(kind, status="Borrador", portal="REOP", worker=employee):
        return ComplianceEvent(company_id=worker.company_id, employee_id=worker.id, authority=portal,
                               event_type=kind, status=status, event_date=date(2026, 12, 21))

    sanctions = [event("Amonestación") for _ in range(27)]
    sanctions.extend([event("Apercibimiento", "Validado"), event("Suspensión", "Observado")])
    db.add_all(sanctions + [
        event("Suspensión", "Aceptado"), event("Amonestación", "Presentado"), event("Apercibimiento", "Anulado"),
        event("Vacaciones", "Exportado"), event("Entrada", "Rechazado"), event("Entrada", portal="REI"),
        event("Entrada", portal="REI"), event("Suspensión", worker=other),
    ])
    db.commit()
    params = dict(company_id=company.id, authority="REI", status="Aceptado")
    page = BeautifulSoup(client.get(CENTER, params=params).text, "html.parser")
    get_count = '.compliance-channel-{} [data-category="{}"] .dl-count'
    assert page.select_one(get_count.format("reop", "entrada")).text == "1"
    assert page.select_one(get_count.format("rei", "entrada")).text == "2"
    assert page.select_one(get_count.format("reop", "vacaciones")).text == "1"
    link = page.select_one(get_count.format("reop", "sanciones"))
    assert link.text == "29"
    first = BeautifulSoup(client.get(link["href"]).text, "html.parser")
    assert first.select_one('[name=category] option[selected]')["value"] == "sanciones"
    assert first.select_one('[name=status] option[selected]').text == "Pendientes"
    assert first.select_one('.app-pagination')["data-total"] == "29"
    assert not first.select('form[action$="events.xlsx"]')
    second = BeautifulSoup(client.get(first.select_one("a[rel=next]")["href"]).text, "html.parser")
    assert {tr["id"] for doc in [first, second] for tr in doc.select(".compliance-event-table tbody tr")} == {
        f"comunicacion-{item.id}" for item in sanctions
    }
    assert second.select_one('[data-page-size-form] [name=category]')["value"] == "sanciones"
    observed = client.get(CENTER, params=dict(company_id=company.id, authority="REOP",
                                               category="sanciones", status="Por corregir"))
    rows = BeautifulSoup(observed.text, "html.parser").select(".compliance-event-table tbody tr")
    assert len(rows) == 1 and "Suspensión" in rows[0].text


@pytest.mark.parametrize("role", ["auxiliar", "empresa"])
def test_shortcut_permissions_match_existing_form_permissions(web_case, role):
    client, db, box, company, employee, other = web_case
    box["user"].role = role
    box["user"].company_id = company.id
    params = dict(company_id=company.id, authority="REOP", prepare="Permiso")
    html = BeautifulSoup(client.get(CENTER, params=params).text, "html.parser")
    assert bool(html.select("[data-prepare]")) == (role == "auxiliar")
    assert bool(html.select("form[data-communication]")) == (role == "auxiliar")
    assert len(html.select(".dl-count")) == 20
    assert not html.select(".dl-prepare-files")
