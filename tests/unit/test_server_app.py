"""The assembled application: routes, live reload, state, and the launcher."""

import logging
import sys
import time
from pathlib import Path

import pytest
import yaml
from starlette.responses import Response
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nya.server import app as server_app
from nya.server.app import NyaProxyApp

AUTH = {"Authorization": "Bearer master"}


def write_config(tmp_path, **root):
    config = {
        "server": {"api_key": ["master", "client"], "logging": {"enabled": False}},
        "apis": {
            "mock": {
                "name": "Mock",
                "endpoint": "https://upstream.test",
                "aliases": ["alias"],
                "headers": {"Authorization": "Bearer ${{keys}}"},
                "variables": {"keys": ["k1"]},
            }
        },
    }
    config.update(root)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    return str(path)


def wait_until(predicate, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def running(tmp_path):
    """A started app whose upstream calls are answered locally."""
    nya_app = NyaProxyApp(config_path=write_config(tmp_path))
    seen = []
    with TestClient(nya_app.app) as client:

        async def fake_execute(request):
            seen.append(request.url)
            return Response(b"upstream", status_code=200)

        nya_app.core.request_executor.execute = fake_execute
        yield nya_app, client, seen


def test_only_liveness_routes_are_public(running):
    _, client, _ = running

    assert client.get("/").json() == {"message": "Welcome to NyaProxy!"}
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/info").status_code == 403
    assert client.get("/metrics").status_code == 403
    assert client.get("/api/mock/v1").status_code == 403


def test_info_metrics_proxy_and_admin_surfaces(running):
    _, client, seen = running

    info = client.get("/info", headers=AUTH).json()
    assert info["apis"]["mock"]["aliases"] == ["alias"]
    assert client.get("/api/alias/v1/x?y=1", headers=AUTH).text == "upstream"
    assert seen == ["https://upstream.test/v1/x?y=1"]
    assert "nyaproxy_queue_hits_total" in client.get("/metrics", headers=AUTH).text
    assert client.get("/dashboard/api/queue", headers=AUTH).status_code == 200
    assert client.get("/config/ui", headers=AUTH).status_code == 200
    assert (
        client.get("/dashboard/api/queue", headers={"Authorization": "Bearer client"})
    ).status_code == 401


def test_browser_login_uses_a_session_cookie_that_never_holds_the_key(running):
    nya_app, client, _ = running

    assert client.get("/dashboard/").status_code == 401
    assert client.post("/login", json={"key": "client"}).status_code == 401
    assert client.post("/login", json={}).status_code == 400

    over_https = client.post("/login", json={"key": "master", "secure": True})
    assert "; Secure" in over_https.headers["set-cookie"]

    response = client.post("/login", json={"key": "master"})
    cookie = response.headers["set-cookie"]

    assert response.status_code == 204
    assert "master" not in cookie
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert client.get("/dashboard/").status_code == 200
    assert client.get("/config/ui").status_code == 200

    nya_app.config.client.set("server.api_key", ["rotated"])
    assert wait_until(lambda: client.get("/dashboard/").status_code == 401)


def test_config_editor_websocket_requires_credentials(running):
    """The editor streams the whole configuration, upstream keys included."""
    _, client, _ = running

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/config/ws/NyaProxy"):
            pass

    with client.websocket_connect("/config/ws/NyaProxy", headers=AUTH) as ws:
        assert ws.receive_json()["data"]["apis"]["mock"]["variables"] == {
            "keys": ["k1"]
        }

    client.post("/login", json={"key": "master"})
    with client.websocket_connect("/config/ws/NyaProxy") as ws:
        assert ws.receive_json()["type"] == "initial_config"


def test_dashboard_can_be_disabled(tmp_path):
    path = write_config(tmp_path)
    config = yaml.safe_load(Path(path).read_text())
    config["server"]["dashboard"] = {"enabled": False}
    Path(path).write_text(yaml.safe_dump(config))

    with TestClient(NyaProxyApp(config_path=path).app) as client:
        assert client.get("/dashboard/api/queue", headers=AUTH).status_code == 404


def test_api_changes_apply_without_a_restart(running):
    nya_app, client, seen = running
    client.get("/api/mock/v1", headers=AUTH)

    nya_app.config.client.set("apis.mock.endpoint", "https://moved.test")
    assert wait_until(
        lambda: nya_app.config.api("mock").endpoint == "https://moved.test"
    )
    client.get("/api/mock/v1", headers=AUTH)

    assert seen == ["https://upstream.test/v1", "https://moved.test/v1"]


def test_removed_api_stops_routing_and_its_state_is_dropped(running):
    nya_app, client, _ = running
    client.get("/api/mock/v1", headers=AUTH)
    assert nya_app.core.control.rate_limiters

    apis = nya_app.config.client.get("apis")
    apis["other"] = apis.pop("mock")
    nya_app.config.client.set("apis", apis)

    assert wait_until(lambda: not nya_app.core.control.rate_limiters)
    assert client.get("/api/mock/v1", headers=AUTH).status_code == 404
    assert client.get("/api/other/v1", headers=AUTH).status_code == 200


def test_config_editor_refuses_a_save_the_settings_models_reject(running):
    """A cross-field rule the JSON Schema cannot express: the save must fail
    in the editor, not be written to disk and rejected afterwards."""
    nya_app, client, _ = running
    config_file = Path(nya_app.config.config_path)
    on_disk = config_file.read_text()

    response = client.put(
        "/config/api/apps/NyaProxy/config/default_settings.key_variable",
        headers=AUTH,
        json={"value": "tokens"},
    )

    assert response.status_code == 400
    assert "missing key variable 'tokens'" in response.json()["detail"]
    assert config_file.read_text() == on_disk
    assert nya_app.config.api("mock").key_variable == "keys"
    assert client.get("/api/mock/v1", headers=AUTH).status_code == 200


def test_reload_reads_edits_made_on_disk(running):
    nya_app, _, _ = running
    path = Path(nya_app.config.config_path)
    config = yaml.safe_load(path.read_text())
    config["default_settings"] = {"queue": {"max_size": 7}}
    path.write_text(yaml.safe_dump(config))

    nya_app.config.reload()

    assert nya_app.config.api("mock").queue.max_size == 7


def test_key_change_applies_live_and_cors_change_asks_for_a_restart(running, caplog):
    nya_app, client, _ = running

    with caplog.at_level(logging.WARNING):
        nya_app.config.client.set("server.api_key", ["rotated"])
        nya_app.config.client.set("server.cors.allow_origins", ["https://a.test"])
        assert wait_until(
            lambda: "restart NyaProxy to apply server.cors" in caplog.text
        )

    assert client.get("/info", headers=AUTH).status_code == 403
    assert client.get("/info", headers={"Authorization": "Bearer rotated"}).is_success


def test_limiter_state_survives_a_restart(tmp_path):
    path = write_config(
        tmp_path,
        default_settings={"rate_limit": {"enabled": True, "key_rate_limit": "1/h"}},
    )

    def start():
        nya_app = NyaProxyApp(config_path=path)

        async def fake_execute(request):
            return Response(status_code=200)

        return nya_app, fake_execute

    nya_app, fake_execute = start()
    with TestClient(nya_app.app) as client:
        nya_app.core.request_executor.execute = fake_execute
        assert client.get("/api/mock/v1", headers=AUTH).status_code == 200
    assert (tmp_path / ".nya_state.json").exists()

    nya_app, fake_execute = start()
    with TestClient(nya_app.app):
        api = nya_app.config.api("mock")
        assert nya_app.core.control.key_limiter("mock", api, "k1").is_limited()


# ---------------------------------------------------------------- launcher


def run_main(monkeypatch, *argv):
    captured = {}
    monkeypatch.setattr(sys, "argv", ["nyaproxy", *argv])
    monkeypatch.setattr(
        server_app.uvicorn, "run", lambda app, **kw: captured.update(app=app, **kw)
    )
    for name in ("CONFIG_PATH", "REMOTE_CONFIG_URL", "SERVER_HOST", "SERVER_PORT"):
        monkeypatch.delenv(name, raising=False)
    server_app.main()
    return captured


def test_main_serves_the_app_on_the_requested_address(monkeypatch, tmp_path):
    path = write_config(tmp_path)

    captured = run_main(
        monkeypatch, "--config", path, "--host", "0.0.0.0", "-p", "9911", "--no-reload"
    )

    assert (captured["host"], captured["port"]) == ("0.0.0.0", 9911)
    assert captured["proxy_headers"] is False
    assert "reload" not in captured
    assert captured["app"].title == "NyaProxy"


def test_main_refuses_a_public_bind_without_a_key(monkeypatch, tmp_path):
    path = write_config(tmp_path, server={})

    with pytest.raises(SystemExit, match="Refusing to start"):
        run_main(monkeypatch, "--config", path, "--host", "0.0.0.0")

    assert run_main(monkeypatch, "--config", path)["host"] == "127.0.0.1"
    assert run_main(
        monkeypatch, "--config", path, "--host", "0.0.0.0", "--allow-unauthenticated"
    )


def test_main_reports_configuration_errors_and_missing_files(monkeypatch, tmp_path):
    path = write_config(tmp_path, default_settings={"queue": {"max_size": 0}})

    with pytest.raises(SystemExit, match="default_settings.queue.max_size"):
        run_main(monkeypatch, "--config", path)
    with pytest.raises(SystemExit, match="not found"):
        run_main(monkeypatch, "--config", str(tmp_path / "absent.yaml"))


def test_check_config_validates_without_serving(monkeypatch, tmp_path, capsys):
    path = write_config(tmp_path)

    assert run_main(monkeypatch, "--config", path, "--check-config") == {}
    assert f"Configuration valid: {path}" in capsys.readouterr().out

    monkeypatch.chdir(tmp_path / "..")
    with pytest.raises(SystemExit, match="No configuration file to validate"):
        run_main(monkeypatch, "--check-config")


def test_first_run_creates_a_starter_config(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    captured = run_main(monkeypatch)

    assert (tmp_path / "config.yaml").exists()
    assert captured["host"] == "127.0.0.1"


def test_create_app_is_configured_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_PATH", write_config(tmp_path))
    monkeypatch.setenv("SERVER_PORT", "9000")
    monkeypatch.delenv("REMOTE_CONFIG_URL", raising=False)

    assert server_app.create_app().title == "NyaProxy"
