"""Integration tests for VICTORIA. All records below are synthetic."""
from datetime import date, datetime, timedelta

import pytest

from app.models import (Company, CompanyRequest, ComplianceEvent, Document, EmployeeExit,
                        LaborDeadline, LaborOperation, MedicalExam, Notification, Payroll,
                        RequestWorkflow, Vacation)
from tests.test_labor_suite import web_case  # noqa: F401

TODAY = date(2026, 12, 21)
NOW = datetime(2026, 12, 21, 10)
URL = "/app/victoria/resumen"
PULSE = "/app/victoria/pulso"


@pytest.fixture
def desk(web_case, monkeypatch):
    client, db, box, company, worker, other = web_case
    monkeypatch.setattr("app.main.current_paraguay_date", lambda: TODAY)
    worker.admission_date = date(2020, 1, 1)
    worker.position = "Auxiliar"
    db.commit()
    return client, db, box["user"], company, worker, other


def test_readonly_private_dashboard_and_scope(desk):
    client, db, user, company, worker, other = desk
    db.add(LaborDeadline(company_id=other.company_id, due_date=TODAY, title="AJENO"))
    db.add(Company(studio_id=user.studio_id, legal_name="Archivada", status="Archivada", ruc="80000110-0"))
    db.commit()
    for path in (URL, PULSE):
        response = client.get(path)
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        assert response.json()["owner"] == f"{user.studio_id}:{user.id}:contador:0"
        assert all(forbidden not in response.text for forbidden in ("AJENO", "3500000", "Archivada", "1000001"))
        assert client.post(path).status_code in (403, 405)
    for key, val in (("company_id", other.company_id), ("employee_id", other.id), ("company_id", 0)):
        assert client.get(URL, params={key: val}).status_code == 404
    for period in ("2027-01", "2026-13", "2026-9", "x"):
        assert client.get(URL, params={"period": period}).status_code == 422
    summary = client.get(URL, params={"employee_id": worker.id}).json()
    assert summary["company"] == company.id and summary["employee"]["name"] == worker.full_name
    assert summary["period"] == "2026-12" and summary["coverage"]["missing"] == 1
    assert db.query(Notification).count() == db.query(Payroll).count() == 0
    assert 'id="vic-welcome"' in client.get("/app").text
    assert 'id="vic-dialog"' not in client.get("/herramientas").text
    assert 'id="vic-advanced"' in client.get("/app/ai").text


def test_request_isolation_including_counts_and_private_dates(desk):
    client, db, user, company, worker, other = desk
    colleague = Company(studio_id=user.studio_id, legal_name="Entidad restringida", ruc="80000333-0")
    db.add(colleague)
    db.flush()
    one = CompanyRequest(company_id=company.id, request_type="Alta", detail="Privado", priority="Alta",
                         status="Falta información", created_at=NOW)
    two = CompanyRequest(company_id=company.id, request_type="Otro trámite", detail="Privado")
    db.add_all([one, two, CompanyRequest(company_id=colleague.id, request_type="Ajeno", detail="Privado")])
    db.flush()
    db.add(RequestWorkflow(request_id=one.id, assigned_user_id=user.id, due_date=TODAY, internal_notes="Privado"))
    for req in (one, two):
        db.add(Notification(recipient_user_id=user.id, studio_id=user.studio_id, event_type="respuesta",
                            related_request_id=req.id, title="Privado", target_url="https://example.invalid"))
    db.add(Notification(recipient_user_id=user.id, studio_id=other.company.studio_id, event_type="respuesta",
                        related_request_id=one.id, title="Privado"))
    db.add(LaborDeadline(company_id=company.id, title="Agenda cliente", due_date=TODAY))
    db.add(Document(company_id=company.id, title="Privado", stored_name="privado",
                    original_name="privado", created_at=NOW))
    db.add(ComplianceEvent(company_id=company.id, event_type="Reposo", authority="REI",
                           status="Observado", event_date=TODAY))
    user.role = "abogado"
    db.commit()
    law = client.get(URL)
    facts = law.json()
    assert not any(word in law.text for word in ("Privado", "Otro trámite", "restringida", "Agenda cliente", "example.invalid"))
    assert facts["coverage"] is None and {r["topic"] for r in facts["cards"]} == {"avisos", "solicitudes"}
    assert next(r for r in facts["cards"] if r["topic"] == "solicitudes")["days"] == 0
    previous = client.get(PULSE).json()
    assert previous["unread"] == 1 and previous["attention"] == 1
    two.status = "Falta información"
    db.commit()
    assert client.get(PULSE).json() == previous
    assert client.get(URL, params={"employee_id": worker.id}).status_code == 404
    assert client.get(URL, params={"company_id": colleague.id}).status_code == 404
    user.role, user.company_id = "empresa", company.id
    db.commit()
    portal = client.get(URL)
    cards = portal.json()["cards"]
    assert {r["topic"] for r in cards} == {"avisos", "solicitudes", "agenda", "documentos"}
    assert all(r["due"] is None for r in cards if r["topic"] == "solicitudes")
    assert not any(word in portal.text for word in ("Privado", "restringida", "example.invalid", "REI", "3500000"))
    assert client.get(PULSE).json()["unread"] == 2
    assert client.get(URL, params={"company_id": colleague.id}).status_code == 404
    html = client.get("/app").text
    assert 'id="vic-dialog"' in html and 'id="vic-company"' not in html and 'id="vic-advanced"' not in html
    assert db.query(Notification).filter(Notification.read_at.is_not(None)).count() == 0


@pytest.mark.parametrize("role,active", [("superadmin", True), ("empresa", True), ("contador", False)])
def test_deny_missing_roles_and_inactive_users(desk, role, active):
    client, db, user, *_ = desk
    user.role, user.active = role, active
    db.commit()
    assert client.get(URL).status_code == client.get(PULSE).status_code == 403


def test_deadline_provenance_and_changes(desk):
    client, db, _, company, worker, other = desk
    original = client.get(PULSE).json()
    db.add(LaborDeadline(company_id=other.company_id, due_date=TODAY, title="Fuera"))
    db.commit()
    assert client.get(PULSE).json() == original
    tomorrow = LaborDeadline(company_id=company.id, due_date=TODAY+timedelta(days=1), title="Agenda", created_at=NOW)
    db.add(tomorrow)
    db.commit()
    assert client.get(PULSE).json()["revision"] != original["revision"]
    for kind, due, status in (("Reposo", None, "Observado"), ("Entrada", None, "Borrador"),
                              ("Aportes", TODAY, "Validado"), ("Salida", TODAY, "Presentado")):
        db.add(ComplianceEvent(company_id=company.id, event_type=kind, event_date=TODAY,
                               created_at=NOW, authority="REI", due_date=due, status=status))
    db.commit()
    facts = client.get(URL).json()
    assert facts["critical"] == 2
    cards = [r for r in facts["cards"] if r["topic"] == "cumplimiento"]
    assert len(cards) == 3 and all(r["recent"] for r in cards)
    assert next(r for r in cards if "Reposo" in r["reason"])["estimated"]
    assert next(r for r in cards if "Entrada" in r["reason"])["days"] is None
    manual = next(r for r in cards if "Aportes" in r["reason"])
    assert manual["days"] == 0 and not manual["estimated"]
    assert client.get(PULSE).json()["attention"] == 1
    tomorrow.status = "Completado"
    db.commit()
    assert not any(r["topic"] == "agenda" for r in client.get(URL).json()["cards"])


def test_month_operations_and_sensitive_fields(desk):
    client, db, user, company, worker, _ = desk
    ids = {"employee_id": worker.id, "company_id": company.id}
    db.add(MedicalExam(**ids, exam_code="ABC", exam_type="Ingreso", exam_date=date(2026, 1, 1),
                       result="No apto", expires_on=TODAY, observations="Secreto"))
    db.add(Vacation(employee_id=worker.id, period_year=2026, start_date=TODAY, end_date=TODAY, created_at=NOW))
    db.add(LaborOperation(**ids, operation_type="advance", status="Pendiente", title="Secreto",
                          effective_date=date(2026, 11, 30), amount=985250, created_at=NOW))
    db.add(Payroll(company_id=company.id, period="2026-11", total_net=512345, notes="Secreto"))
    db.commit()
    response = client.get(URL, params={"period": "2026-11"})
    assert not any(value in response.text for value in ("No apto", "Secreto", "985250", "512345"))
    cards = response.json()["cards"]
    assert {"salarios", "movimientos", "vacaciones", "examenes"} <= {r["topic"] for r in cards}
    assert any(r["title"] == "Diferencias de nómina" and r["priority"] == 0 for r in cards)
    assert all(r["href"].startswith("/app/") and client.get(r["href"]).status_code == 200 for r in cards)
    user.role = "auxiliar"
    db.add(EmployeeExit(**ids, effective_date=TODAY, status="Programado", reason="resignation", initiated_by="employee"))
    db.commit()
    topics = {r["topic"] for r in client.get(URL).json()["cards"]}
    assert "egresos" in topics and not {"movimientos", "vacaciones", "examenes"} & topics


def test_busy_workspace_preserves_other_topics(desk):
    client, db, _, company, *_ = desk
    db.add_all(LaborDeadline(company_id=company.id, title=f"Tarea {i}", due_date=TODAY) for i in range(130))
    db.commit()
    facts = client.get(URL).json()
    assert facts["limited"] and facts["critical"] == 130
    assert len(facts["cards"]) == facts["total"] - 10
    assert any(r["topic"] == "salarios" for r in facts["cards"])


def test_closed_case_resurfaces_only_for_visible_activity(desk):
    from app.models import RequestAttachment, RequestComment
    client, db, user, company, *_ = desk
    user.role, user.company_id = "empresa", company.id
    old = NOW - timedelta(days=20)
    case = CompanyRequest(company_id=company.id, request_type="Alta", detail="Secreto", status="Resuelta",
                          created_at=old, resolved_at=old)
    db.add(case)
    db.commit()
    before = client.get(PULSE).json()
    db.add(RequestComment(request_id=case.id, visibility="Interno", body="Secreto", created_at=NOW))
    db.add(Notification(studio_id=user.studio_id, recipient_user_id=user.id, event_type="nota_interna",
                        title="Secreto", related_request_id=case.id))
    db.commit()
    assert client.get(PULSE).json() == before
    assert not client.get(URL).json()["cards"]
    db.add(RequestAttachment(request_id=case.id, stored_name="Secreto", original_name="Secreto", created_at=NOW))
    db.add(RequestComment(request_id=case.id, visibility="Empresa", body="Secreto", created_at=NOW))
    db.commit()
    assert client.get(PULSE).json()["revision"] != before["revision"]
    response = client.get(URL)
    assert "Secreto" not in response.text
    row, = response.json()["cards"]
    assert row["recent"] and not row["pending"] and row["topic"] == "solicitudes"
