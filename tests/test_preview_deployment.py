import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from news_scraper.api import create_app
from news_scraper.auth import COOKIE_NAME, create_user, validate_auth_settings
from news_scraper.db.session import get_initialized_engine
from news_scraper.settings import get_settings, load_sources

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://preview.example.invalid"
PASSWORD = "Synthetic preview fixture password!"


@pytest.fixture
def preview_settings(monkeypatch, tmp_path):
    for key in os.environ.copy():
        if key.startswith("NEWS_"):
            monkeypatch.delenv(key)
    for line in (ROOT / ".env.preview.example").read_text().splitlines():
        if line and not line.startswith("#"):
            key, value = line.split("=", 1)
            monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    try:
        template = get_settings()
        assert template.database_url == "sqlite:///data/preview.db"
        assert template.sources_file == Path("config/sources.demo.yaml")
        with pytest.raises(ValueError, match="crawler contact"):
            template.validate_deployment()
        monkeypatch.setenv("NEWS_AUTH_ORIGIN", ORIGIN)
        monkeypatch.setenv("NEWS_CONTACT_URL", "https://owner.example.invalid/contact")
        monkeypatch.setenv("NEWS_DATABASE_URL", f"sqlite:///{tmp_path / 'preview.db'}")
        get_settings.cache_clear()
        yield get_settings()
    finally:
        get_settings.cache_clear()


def test_preview_configuration(preview_settings):
    settings = preview_settings
    settings.validate_deployment()
    validate_auth_settings(settings)
    assert settings.environment == "production"
    assert settings.auth_cookie_secure and settings.embedded_scheduler
    assert settings.auth_session_ttl_seconds == 3600
    assert settings.proxy_ips == "127.0.0.1"
    assert not settings.api_docs_enabled
    sources = load_sources(ROOT / settings.sources_file)
    assert set(sources) == {"demo-wire", "tech-bulletin", "green-journal"}
    for slug, source in sources.items():
        assert source.enabled
        assert source.access.allowed_domains == ["127.0.0.1"]
        prefix = "" if slug == "demo-wire" else "/" + slug
        assert [endpoint.url for endpoint in source.endpoints] == [f"http://127.0.0.1:8765{prefix}/feed.xml"]


@pytest.fixture
def proxied_preview(preview_settings):
    settings = preview_settings
    engine = get_initialized_engine(settings.database_url)
    create_user(engine, "reviewer", PASSWORD, "viewer")
    sources = load_sources(ROOT / settings.sources_file)
    # Prevent scheduled network requests during the test.
    for source in sources.values():
        source.endpoints[0].schedule = "0 0 31 12 *"
    app = create_app(engine, settings, sources_loader=lambda: sources)
    return ProxyHeadersMiddleware(app, trusted_hosts=settings.proxy_ips)


def test_preview_login_through_trusted_proxy(proxied_preview):
    # Simulate the HTTP hop after TLS termination by the loopback proxy.
    with TestClient(proxied_preview, base_url="http://preview.example.invalid",
                    client=("127.0.0.1", 50000),
                    headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.10",
                             "Origin": ORIGIN}) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        page = client.get("/login")
        assert page.status_code == 200
        assert page.headers["strict-transport-security"] == "max-age=31536000"
        assert client.get("/articles").status_code == 401
        credentials = {"username": "reviewer", "password": PASSWORD}
        assert client.post("/auth/login", json=credentials,
                           headers={"Origin": "https://other.example.invalid"}).status_code == 403
        assert client.post("/auth/login", json={**credentials, "password": "wrong"}).status_code == 401
        response = client.post("/auth/login", json=credentials)
        assert response.status_code == 200
        cookie = response.headers["set-cookie"].lower()
        assert all(flag in cookie for flag in ("secure", "httponly", "samesite=strict", "max-age=3600"))
        # The real browser sends its Secure cookie over HTTPS; manually forward
        # it here because the test client's transport represents the HTTP hop.
        client.headers["Cookie"] = f"{COOKIE_NAME}={response.cookies[COOKIE_NAME]}"
        assert client.get("/auth/me").json() == {"username": "reviewer", "role": "viewer"}
        assert client.get("/articles").status_code == 200
        for path in ("/failures", "/stats/summary", "/scheduler/status", "/openapi.json",
                     "/articles/1?include_body=true"):
            assert client.get(path).status_code == 403
        assert client.post("/auth/logout").status_code == 200
        assert client.get("/articles").status_code == 401


@pytest.mark.parametrize("peer,headers,expected", [
    ("203.0.113.10", {"X-Forwarded-Proto": "https"}, 400),
    ("127.0.0.1", {}, 400),
    ("127.0.0.1", {"X-Forwarded-Proto": "http"}, 400),
    ("127.0.0.1", {"X-Forwarded-Proto": "https", "Host": "other.example.invalid"}, 400),
])
def test_preview_rejects_untrusted_transport(proxied_preview, peer, headers, expected):
    with TestClient(proxied_preview, base_url="http://preview.example.invalid",
                    client=(peer, 50000), headers=headers) as client:
        assert client.get("/login").status_code == expected
