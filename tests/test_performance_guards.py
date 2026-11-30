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
