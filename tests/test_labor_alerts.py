from datetime import UTC, date, datetime, timedelta

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import main, notification_worker
from app.labor_alerts import (
    AGENDA, COMPLIANCE, LEAVE, MILESTONES, REVIEW, anniversary_alerts, labor_alerts,
    sync_labor_alerts,
)
from app.models import (
    ComplianceEvent, Employee, EmployeeExit, EmploymentPeriod, LaborDeadline,
    Notification, NotificationDelivery, User, Vacation,
)
from tests.test_labor_suite import web_case  # noqa: F401


@pytest.mark.parametrize("start,first,due,years", [
    (date(2022, 6, 20), date(2026, 12, 20), date(2027, 6, 20), 5),
    (date(2017, 6, 20), date(2026, 12, 20), date(2027, 6, 20), 10),
    (date(2020, 2, 29), date(2024, 8, 28), date(2025, 2, 28), 5),
    (date(2018, 8, 31), date(2028, 2, 29), date(2028, 8, 31), 10),
    (date(2022, 8, 31), date(2027, 2, 28), date(2027, 8, 31), 5),
])
def test_six_calendar_months_inclusive_and_no_backfill_of_past_anniversaries(web_case, start, first, due, years):
    _, db, box, company, employee, outsider = web_case
    employee.admission_date = outsider.admission_date = start
    db.commit()

    def project(day):
        return list(anniversary_alerts(db, company.studio_id, day))

    assert not project(first - timedelta(days=1))
    for day in (first, due - timedelta(days=12), due):
        only, = project(day)
        assert only.kind == MILESTONES[years] and only.due == due
        assert only.url == f"/app/employees/{employee.id}"
        assert employee.full_name in only.title and company.legal_name in only.body
    assert not project(due + timedelta(days=1))
    assert not project(date(start.year + 3, 2, 1))


def test_single_read_state_rearmed_only_at_local_thresholds(web_case):
    _, db, box, company, employee, _ = web_case
    user = box["user"]
    employee.admission_date = date(2017, 6, 20)
    db.commit()

    def refresh(day):
        sync_labor_alerts(db, user, day)
        db.commit()
        return db.scalars(select(Notification)).one()

    first = refresh(date(2026, 12, 20))
    for previous, boundary in [(date(2026, 12, 20), date(2027, 5, 21)),
                               (date(2027, 5, 21), date(2027, 6, 13)),
                               (date(2027, 6, 13), date(2027, 6, 20))]:
        first.read_at = datetime.combine(previous, datetime.min.time(), tzinfo=UTC) + timedelta(hours=14)
        db.commit()
        assert refresh(boundary - timedelta(days=1)).read_at
        result = refresh(boundary)
        assert first.id == result.id and result.read_at is None
    first.read_at = datetime(2027, 6, 20, 1, 45, tzinfo=UTC)  # still June 19 in Asunción
    db.commit()
    assert refresh(date(2027, 6, 20)).read_at is None
    first.read_at = datetime(2027, 6, 20, 10, tzinfo=UTC)
    db.commit()
    assert refresh(date(2027, 6, 20)).read_at
    assert db.scalar(select(func.count(NotificationDelivery.id))) == 0


def test_current_period_wins_and_ambiguous_seniority_requires_review(web_case):
    _, db, box, company, employee, _ = web_case
    day = date(2026, 12, 20)
    employee.admission_date = date(2024, 5, 1)
    historical = EmploymentPeriod(employee_id=employee.id, admission_date=date(2017, 2, 1),
        termination_date=date(2023, 11, 1), status="Cerrado", position="A", source="test", created_by="qa")
    active = EmploymentPeriod(employee_id=employee.id, admission_date=employee.admission_date, status="Vigente",
        seniority_from=historical.admission_date, position="B", source="test", created_by="qa")
    db.add_all([historical, active])
    db.commit()

    def refresh():
        sync_labor_alerts(db, box["user"], day)
        db.commit()
        return db.scalars(select(Notification)).all()

    item, = refresh()
    assert item.event_type == MILESTONES[10] and "reconocida" in item.body
    active.seniority_from = None
    assert [n.event_type for n in refresh()] == [REVIEW]
    active.seniority_from = active.admission_date
    assert not refresh()
    active.status = "Preparado"
    assert [n.event_type for n in refresh()] == [REVIEW]
    employee.status = "Desvinculado"
    assert not refresh()


def test_exit_and_archive_withdraw_only_managed_notifications(web_case):
    _, db, box, company, employee, _ = web_case
    employee.admission_date = date(2022, 3, 5)
    user = box["user"]
    db.add(Notification(studio_id=company.studio_id, recipient_user_id=user.id,
                        event_type="solicitud_creada", title="Conservar"))
    db.commit()

    def refresh():
        db.commit()
        sync_labor_alerts(db, user, date(2026, 12, 21))
        db.commit()
        return set(db.scalars(select(Notification.event_type)))

    expected = {"solicitud_creada", MILESTONES[5]}
    assert refresh() == expected
    exit_record = EmployeeExit(employee_id=employee.id, company_id=company.id, reason="resignation",
                               initiated_by="employee", status="Programado", effective_date=date(2027, 3, 4))
    db.add(exit_record)
    assert refresh() == {"solicitud_creada"}
    exit_record.status = "Cancelado"
    assert refresh() == expected
    exit_record.status = "Efectivo"
    exit_record.effective_date = date(2021, 2, 1)
    assert refresh() == expected
    employee.termination_date = date(2027, 1, 1)
    assert refresh() == {"solicitud_creada"}
    employee.termination_date = None
    company.status = "Archivada"
    assert refresh() == {"solicitud_creada"}


def test_reminders_include_only_open_deadlines_and_upcoming_approved_leave(web_case):
    _, db, box, company, employee, _ = web_case
    day = date(2026, 12, 20)
    employee.admission_date = date(2025, 9, 1)
    for n, status in [(7, "Pendiente"), (8, "Pendiente"), (0, "Completado"), (-1, "Cancelado")]:
        db.add(LaborDeadline(company_id=company.id, title=f"Tarea {n}",
                             due_date=day + timedelta(days=n), status=status))
    for n, status in [(7, "Aprobada"), (8, "Aprobada"), (1, "Pendiente"), (0, "Anulada")]:
        db.add(Vacation(employee_id=employee.id, period_year=2026, start_date=day + timedelta(days=n),
                        end_date=day + timedelta(days=n+12), status=status))
    for authority, days, status in [
        ("REOP", -2, "Borrador"), ("REOP", 1, "Validado"), ("REOP", 8, "Borrador"),
        ("REI", 7, "Observado"), ("REI", -1, "Presentado"), ("REI", 1, "Anulado"),
    ]:
        db.add(ComplianceEvent(company_id=company.id, authority=authority, event_type="Entrada",
                               event_date=day, due_date=day + timedelta(days=days), status=status))
    db.commit()
    alerts = list(labor_alerts(db, company.studio_id, day))
    assert sorted(a.kind for a in alerts) == sorted([LEAVE, AGENDA, COMPLIANCE, COMPLIANCE])
    assert any("REOP" in a.body and "2 comunicaciones" in a.body and a.due == day - timedelta(days=2)
               for a in alerts)
    assert any("REI" in a.body and "1 comunicación" in a.body for a in alerts)
    assert any(a.kind == AGENDA and a.title == "Tarea 7" for a in alerts)
    assert any(a.kind == LEAVE and f"employee_id={employee.id}" in a.url for a in alerts)


def test_hourly_sweep_scoped_idempotent_and_no_mail(web_case, monkeypatch):
    client, db, box, company, employee, outsider = web_case
    monkeypatch.setattr(notification_worker, "SessionLocal", sessionmaker(bind=db.bind, autoflush=False))
    employee.admission_date = outsider.admission_date = date(2022, 6, 20)
    for role in ("administrador", "auxiliar", "abogado", "empresa", "superadmin", "contador"):
        db.add(User(studio_id=company.studio_id, full_name=role, email=f"{role}@example.invalid",
                    password_hash="unused", role=role, active=role != "contador"))
    db.commit()
    for _ in range(2):
        notification_worker.sync_studio_reminders(date(2026, 12, 20))
    rows = db.execute(select(User.role, Notification).join(User, User.id == Notification.recipient_user_id)).all()
    assert sorted(role for role, _ in rows) == ["administrador", "auxiliar", "contador"]
    assert all(n.title == employee.full_name for _, n in rows)
    assert db.scalar(select(func.count(NotificationDelivery.id))) == 0
    assert client.get("/app/notifications/unread-count").json()["count"] == 1
    box["user"].role = "empresa"
    assert client.get("/app/notifications/unread-count").json()["count"] == 0
    assert "Persona sintética" not in client.get("/app/notifications").text


def test_dashboard_inbox_filters_and_calendar_share_one_date(web_case, monkeypatch):
    client, db, box, company, employee, outsider = web_case
    monkeypatch.setattr(main, "current_paraguay_date", lambda: date(2026, 12, 20))
    employee.admission_date = outsider.admission_date = date(2022, 6, 20)
    employee.employee_code = 987
    db.commit()
    assert client.get("/app").status_code == 200
    assert client.get("/app/notifications/unread-count").json()["count"] == 1
    url = "/app/notifications?topic=5&q=987"
    page = BeautifulSoup(client.get(url).text, "html.parser")
    result = page.select_one("article.notification-item")
    assert "5 años de antigüedad" in result.get_text() and "20/06/2027" in result.get_text()
    assert "En 6 meses" in result.get_text()
    assert "Persona ajena" not in page.get_text()
    assert "Persona sintética" not in client.get("/app/notifications?topic=10").text
    agenda = client.get(f"/app/calendar?company_id={company.id}&employee_id={employee.id}")
    assert agenda.status_code == 200 and "5 años de antigüedad" in agenda.text and "20/06/2027" in agenda.text
    form = result.select_one('form[action$="/open"]')
    action = form["action"]
    assert client.post(action).status_code == 403
    opened = client.post(action, data={"csrf_token": form.select_one('input[name="csrf_token"]')["value"]},
                         follow_redirects=False)
    assert opened.status_code == 303 and opened.headers["location"] == f"/app/employees/{employee.id}"
    assert client.get("/app/notifications/unread-count").json()["count"] == 0
    assert "Persona sintética" not in client.get("/app/notifications?filter_value=unread").text
    assert "Persona sintética" in client.get("/app/notifications?filter_value=read").text


def test_more_than_100_results_can_be_searched_and_paginated(web_case, monkeypatch):
    client, db, _, company, employee, _ = web_case
    monkeypatch.setattr(main, "current_paraguay_date", lambda: date(2026, 12, 20))
    employee.admission_date = date(2023, 6, 20)
    db.add_all([Employee(company_id=company.id, document_number=str(3000000 + i),
                         full_name=f"Equipo {i}", admission_date=date(2017, 5, 1)) for i in range(106)])
    db.commit()
    response = client.get("/app/notifications?topic=10&page=5")
    page = BeautifulSoup(response.text, "html.parser")
    assert page.select_one("[data-pagination]")["data-total"] == "106"
    assert len(page.select(".notification-item")) == 6
    assert "Equipo 105" in client.get("/app/notifications?topic=10&q=Equipo+105").text
    assert "Equipo 105" not in client.get("/app/notifications?topic=10&q=%25").text


def test_read_action_retains_filters_and_does_not_redirect_outside_inbox(web_case, monkeypatch):
    client, db, _, _, employee, _ = web_case
    monkeypatch.setattr(main, "current_paraguay_date", lambda: date(2026, 12, 20))
    employee.admission_date = date(2022, 6, 20)
    db.commit()
    page = BeautifulSoup(client.get("/app/notifications?topic=5&q=Persona").text, "html.parser")
    form = page.select_one('article form[action$="/read"]')
    data = {i["name"]: i["value"] for i in form.select("input")}
    result = client.post(form["action"], data=data, follow_redirects=False)
    assert result.status_code == 303
    assert "topic=5" in result.headers["location"] and "q=Persona" in result.headers["location"]
    result = client.post(form["action"], data=dict(data, back="//other.invalid"), follow_redirects=False)
    assert result.headers["location"] == "/app/notifications"


def test_bell_sync_runs_once_per_day_and_inbox_rechecks_corrections(web_case, monkeypatch):
    client, db, _, _, employee, _ = web_case
    now = [date(2026, 12, 19)]
    monkeypatch.setattr(main, "current_paraguay_date", lambda: now[0])
    employee.admission_date = date(2022, 6, 20)
    db.commit()
    path = "/app/notifications/unread-count"
    assert client.get(path).json() == {"count": 0}
    now[0] += timedelta(days=1)
    assert client.get(path).json() == {"count": 1}
    employee.admission_date = date(2024, 6, 20)
    db.commit()
    assert client.get(path).json() == {"count": 1}
    assert "Persona sintética" not in client.get("/app/notifications").text
    assert client.get(path).json() == {"count": 0}
