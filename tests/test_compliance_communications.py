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
