import json
import logging
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from news_scraper.api import create_app
from news_scraper.auth import create_user
from news_scraper.dashboard import DASHBOARD_HTML, LOGIN_HTML
from news_scraper.db.session import get_initialized_engine
from news_scraper.logging_config import JsonFormatter
from news_scraper.pipeline.ingest import run_source
from news_scraper.settings import Settings
from test_pipeline import build, healthy_handler

ORIGIN = "https://testserver"
PASSWORD = "Synthetic deployment test password!"


def production_settings(**overrides):
    values = {
        "environment": "production", "auth_origin": ORIGIN,
        "embedded_scheduler": True, "trusted_proxy_ips": "172.29.247.2",
        "contact_url": "https://ci.example.invalid/contact",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.mark.parametrize("overrides", [
    {"auth_origin": "http://testserver"},
    {"auth_cookie_secure": False},
    {"embedded_scheduler": False},
    {"trusted_proxy_ips": ""},
    {"trusted_proxy_ips": "*"},
    {"trusted_proxy_ips": "172.29.247.0/24"},
    {"contact_url": "https://example.com/contact"},
])
def test_production_rejects_unsafe_config(overrides):
    with pytest.raises(ValueError):
        production_settings(**overrides).validate_deployment()


def test_development_defaults():
    settings = Settings()
    settings.validate_deployment()
    assert settings.api_docs_enabled
    assert not settings.embedded_scheduler
    assert settings.proxy_ips == ""
    assert not production_settings().api_docs_enabled


def test_health_reports_database_error(tmp_path, monkeypatch):
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'health.db'}")
    app = create_app(engine, Settings(auth_origin=ORIGIN))
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/healthz").json() == {"status": "ok"}

        def unavailable():
            raise OperationalError("SELECT 1", {}, Exception("sensitive db information"))

        monkeypatch.setattr(engine, "connect", unavailable)
        response = client.get("/healthz")
        assert response.status_code == 503 and response.json() == {"status": "unhealthy"}


def test_production_scheduler_shares_runner_and_shuts_down(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    create_user(engine, "admin", PASSWORD, "admin")
    created = []

    def factory(source):
        created.append(source.id)
        return fetcher

    app = create_app(engine, production_settings(), sources_loader=lambda: {cfg.id: cfg},
                     fetcher_factory=factory)
    assert app.state.scheduler is None
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        scheduler = app.state.scheduler
        runner = app.state.source_runners[cfg.id]
        assert scheduler.running
        assert scheduler.get_jobs()[0].func.__self__ is runner
        assert runner.fetcher is fetcher
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.post("/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 200
        data = client.get("/scheduler/status").json()
        assert data["state"] == "running" and data["enabled"]
        (job,) = data["jobs"]
        assert job["source"] == cfg.id and job["last_discovery_attempt_at"]
        assert datetime.fromisoformat(job["next_run_at"]) == scheduler.get_jobs()[0].next_run_time
        failed = client.get("/articles?status=failed").json()["items"][0]["id"]
        assert client.post(f"/articles/{failed}/retry").status_code == 200
        assert created == [cfg.id]
        assert app.state.source_runners[cfg.id] is runner
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 200
        page = client.get("/").text
        assert 'href="/openapi.json"' in page
        assert 'id="admin-nav" aria-label="Administration" hidden' in page
    assert not scheduler.running and not app.state.source_runners
    assert runner._fetcher is None


def test_scheduler_unavailable_health(tmp_path):
    engine, cfg, _ = build(tmp_path, healthy_handler)
    create_user(engine, "admin", PASSWORD, "admin")
    app = create_app(engine, production_settings(), sources_loader=lambda: {cfg.id: cfg})
    # Without lifespan startup, an expected scheduler is unavailable.
    client = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert client.get("/healthz").status_code == 503
    assert client.post("/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 200
    data = client.get("/scheduler/status").json()
    assert data["enabled"] and data["state"] == "unavailable" and data["jobs"] == []


def test_scheduler_status_before_first_collection_and_when_paused(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    cfg.endpoints[0].schedule = "0 0 31 12 *"
    create_user(engine, "admin", PASSWORD, "admin")
    app = create_app(engine, production_settings(), sources_loader=lambda: {cfg.id: cfg},
                     fetcher_factory=lambda c: fetcher)
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        assert client.post("/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 200
        data = client.get("/scheduler/status").json()
        (job,) = data["jobs"]
        assert data["state"] == "running" and not job["running"]
        assert job["next_run_at"] and job["last_started_at"] is None and job["last_finished_at"] is None
        assert job["last_discovery_attempt_at"] is None and data["discovery_history"] == []
        app.state.scheduler.pause()
        paused = client.get("/scheduler/status").json()
        assert paused["state"] == "paused" and paused["jobs"][0]["next_run_at"] is None
        app.state.scheduler.resume()


def test_production_transport_and_host_validation(tmp_path):
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'http.db'}")
    app = create_app(engine, production_settings())
    client = TestClient(app, base_url=ORIGIN)
    assert client.get("http://testserver/login").status_code == 400
    assert client.get("https://untrusted.test/login").status_code == 400
    response = client.get("/login")
    assert response.status_code == 200
    assert response.headers["strict-transport-security"] == "max-age=31536000"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert "'unsafe-inline'" not in response.headers["content-security-policy"]
    response = client.options("/sources", headers={"Origin": "https://other.test",
                                                   "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in response.headers


def test_frontend_assets_are_served_under_same_origin_csp(tmp_path):
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'csp.db'}")
    client = TestClient(create_app(engine, Settings(auth_origin=ORIGIN)), base_url=ORIGIN)
    response = client.get("/login")
    csp = response.headers["content-security-policy"]
    assert "script-src 'self';" in csp
    assert "style-src 'self';" in csp
    assert "connect-src 'self';" in csp
    assert "'unsafe-inline'" not in csp
    for page in (DASHBOARD_HTML, LOGIN_HTML):
        assert "<script>" not in page and "<style>" not in page
        assert 'href="/assets/styles.css"' in page
    for path, mime in (
        ("/assets/styles.css", "text/css"),
        ("/assets/api.js", "javascript"),
        ("/assets/login.js", "javascript"),
        ("/assets/dashboard.js", "javascript"),
        ("/assets/live.mjs", "javascript"),
        ("/assets/demo/ferry.svg", "image/svg+xml"),
    ):
        asset = client.get(path)
        assert asset.status_code == 200 and mime in asset.headers["content-type"]
        assert asset.headers["cache-control"] == "no-store"
    assert client.get("/assets/.env").status_code == 404
    assert client.get("/assets/../dashboard.py").status_code == 404


def test_json_log_formatter():
    record = logging.LogRecord("app", logging.INFO, "", 0, "http_request", (), None)
    record.status = 200
    record.method = "GET"
    payload = json.loads(JsonFormatter().format(record))
    assert payload["event"] == "http_request"
    assert payload["status"] == 200 and payload["method"] == "GET"
