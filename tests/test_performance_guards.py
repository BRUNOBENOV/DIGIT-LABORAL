from unittest.mock import Mock

from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from app.database import _write_tenant_context
from app.static_assets import VersionedStaticFiles, static_asset_app


def test_tenant_context_uses_single_transaction_local_round_trip():
    connection = Mock()
    _write_tenant_context(connection, {"user_id": 12, "studio_id": 34, "user_role": "contador"})
    connection.execute.assert_called_once()
    statement, params = connection.execute.call_args.args
    assert str(statement).count("set_config(") == 4
    assert str(statement).count(", true)") == 4
    assert params == {"user_id": "12", "studio_id": "34", "user_role": "contador", "superadmin": "false"}
    connection.reset_mock()
    _write_tenant_context(connection, {})
    assert connection.execute.call_args.args[1] == {
        "user_id": "", "studio_id": "", "user_role": "", "superadmin": "false"
    }


def test_versioned_public_assets_are_cached_compressed_and_revalidated(tmp_path):
    payload = "body { color: navy; }\n" * 200
    (tmp_path / "app.css").write_text(payload)
    (tmp_path / "logo.png").write_bytes(b"x" * 3000)
    app = Starlette(routes=[Mount("/static", app=static_asset_app(
        VersionedStaticFiles(directory=tmp_path, version="2.7.38")), name="static")])
    with TestClient(app) as client:
        response = client.get("/static/app.css?v=2.7.38", headers={"Accept-Encoding": "gzip"})
        assert response.text == payload
        assert response.headers["cache-control"] == "public, max-age=3600"
        assert response.headers["content-encoding"] == "gzip"
        assert "accept-encoding" in response.headers["vary"].lower()
        cached = client.get("/static/app.css?v=2.7.38", headers={"If-None-Match": response.headers["etag"]})
        assert cached.status_code == 304
        assert "max-age=3600" in cached.headers["cache-control"]
        assert "must-revalidate" in client.get("/static/app.css").headers["cache-control"]
        assert "must-revalidate" in client.get("/static/app.css?v=2.7.37").headers["cache-control"]
        assert "content-encoding" not in client.get("/static/logo.png?v=2.7.38").headers
        assert client.get("/static/missing.css?v=2.7.38").status_code == 404

from tests.test_labor_suite import web_case  # noqa: F401


def test_salary_preview_skips_visual_queries_and_reuses_history(web_case):
    from sqlalchemy import event
    from app import calculator_routes as routes
    from tests.test_labor_suite import salary

    _, db, box, company, employee, _ = web_case
    queries = []
    def record(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement.lower())
    event.listen(db.bind, "before_cursor_execute", record)
    try:
        data = salary(company_id=str(company.id), employee_id=str(employee.id))
        scoped = routes.private_context(db, box["user"], data, include_ui=False)
        assert scoped["companies"] == scoped["employees"] == scoped["history"] == []
        assert scoped["employee"].id == employee.id
        routes.add_salary_period_warnings({"kind": "salary", "period": data["month"]},
                                         db, scoped, data)
    finally:
        event.remove(db.bind, "before_cursor_execute", record)
    assert sum("from salary_history" in q for q in queries) == 1
    assert not any("from calculation_records" in q for q in queries)


def test_salary_history_preloaded_empty_and_nonempty_are_equivalent(web_case):
    from datetime import date
    from app.salary_history import employee_salary_history, salary_for_period
    from app.models import SalaryHistory
    _, db, _, _, employee, _ = web_case
    employee.admission_date = date(2024, 1, 1)
    db.commit()
    start, end = date(2026, 9, 1), date(2026, 9, 30)
    assert salary_for_period(db, employee, start, end, history=[]) == salary_for_period(db, employee, start, end)
    db.add(SalaryHistory(employee_id=employee.id, previous_salary=3500000, new_salary=3800000,
                         effective_from=date(2026, 9, 15)))
    db.commit()
    history = employee_salary_history(db, employee.id)
    assert salary_for_period(db, employee, start, end, history=history) == salary_for_period(db, employee, start, end)


def test_novelties_query_excludes_old_single_day_movements(web_case):
    from datetime import date
    import json
    from sqlalchemy import event
    from app.models import LaborOperation
    from app.salary_novelties import salary_novelties
    _, db, _, company, employee, _ = web_case
    for day, end in [(date(2026, 8, 1), None), (date(2026, 9, 5), None),
                     (date(2026, 8, 30), date(2026, 9, 2))]:
        db.add(LaborOperation(company_id=company.id, employee_id=employee.id,
            operation_type="discipline", title=str(day), effective_date=day, end_date=end,
            status="Aprobado", payload_json=json.dumps({"subtype": "Suspensión", "pay_treatment": "unpaid"})))
    db.commit()
    queries = []
    def record(conn, cursor, statement, parameters, context, executemany):
        if "from labor_operations" in statement.lower():
            queries.append(statement.lower())
    event.listen(db.bind, "before_cursor_execute", record)
    try:
        proposal = salary_novelties(db, company.id, employee.id, "2026-09")
    finally:
        event.remove(db.bind, "before_cursor_execute", record)
    assert proposal["unpaid_days"] == 3
    assert len(proposal["events"]) == 2
    # The advance proposal can use its own query; only attendance/discipline
    # should have this date-window predicate.
    assert sum("labor_operations.effective_date >=" in q for q in queries) == 1
