import re
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware
from app import victoria_bridge as bridge


def test_bridge_scope_and_aggregate_response(monkeypatch):
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test")
    user = SimpleNamespace(id=1, studio_id=2)
    def roles(*allowed):
        assert allowed == ("administrador", "contador")
        return lambda: user
    expected = {"schema": 2, "period": "2026-11", "generatedAt": "2026-12-12T13:00:00+00:00",
                "counts": dict.fromkeys(bridge.COUNT_KEYS, 0)}
    monkeypatch.setattr(bridge, "collect_summary", lambda db, ids, statuses, today: expected)
    bridge.register_victoria_bridge(app, get_db=lambda: None, require_roles=roles,
        company_ids_for_user=lambda db, user: [3], pending_statuses=["Borrador"], secret_key="test")
    client = TestClient(app)
    assert client.get("/api/victoria/summary").status_code == 403
    page = client.get("/app/victoria-bridge")
    assert page.status_code == 200
    assert "Autorizar conexión" in page.text
    scope = re.search(r'binding="([a-f0-9]{64})"', page.text).group(1)
    response = client.get("/api/victoria/summary", headers={"X-Victoria-Scope": scope})
    assert response.json() == expected
    assert response.headers["cache-control"] == "no-store"
    user.studio_id = 9
    assert client.get("/api/victoria/summary", headers={"X-Victoria-Scope": scope}).status_code == 403
    assert len(bridge.ORIGINS) == 2
