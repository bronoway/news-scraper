import time

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from news_scraper.api import create_app
from news_scraper.auth import COOKIE_NAME, create_user, reset_password, token_hash, validate_auth_settings
from news_scraper.db.models import AuthSession, User
from news_scraper.db.session import get_initialized_engine
from news_scraper.settings import Settings

ORIGIN = "https://testserver"
PASSWORD = "Synthetic fixture password!"


@pytest.fixture
def auth_api(tmp_path):
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'auth.db'}")
    create_user(engine, "admin", PASSWORD, "admin")
    create_user(engine, "reader", PASSWORD, "viewer")
    settings = Settings(auth_origin=ORIGIN)
    app = create_app(engine, settings)
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        yield client, engine, app
    engine.dispose()


def login(client, username="admin", password=PASSWORD):
    return client.post("/auth/login", json={"username": username, "password": password})


@pytest.mark.parametrize("path", ["/sources", "/sources/x/health", "/articles", "/articles/1",
                                  "/failures", "/stats/summary", "/scheduler/status", "/auth/me", "/docs", "/redoc", "/openapi.json"])
def test_unauthenticated_reads(auth_api, path):
    client, _, _ = auth_api
    assert client.get(path).status_code == 401


def test_unauthenticated_dashboard_and_writes(auth_api):
    client, _, _ = auth_api
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert client.get("/login").status_code == 200
    assert client.post("/articles/1/retry").status_code == 401
    assert client.post("/auth/logout").status_code == 401


def test_login_cookie_and_hashed_storage(auth_api):
    client, engine, _ = auth_api
    response = login(client, "ADMIN")
    assert response.status_code == 200
    assert response.json() == {"username": "admin", "role": "admin"}
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    assert "max-age=3600" in cookie
    assert response.headers["cache-control"] == "no-store"
    token = client.cookies.get(COOKIE_NAME)
    with Session(engine) as session:
        saved = session.exec(select(AuthSession)).one()
        assert saved.token_hash == token_hash(token) and saved.token_hash != token
        assert saved.expires_at - saved.created_at == 3600
        user = session.exec(select(User).where(User.username == "admin")).one()
        assert user.password_hash.startswith("$argon2id$")
        assert PASSWORD not in user.password_hash
    assert client.get("/auth/me").json()["role"] == "admin"
    assert 'href="/docs"' in client.get("/").text
    assert client.get("/login", follow_redirects=False).status_code == 303
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 200


def test_wrong_password_and_unknown_username_are_indistinguishable(auth_api):
    client, _, _ = auth_api
    wrong = login(client, password="wrong")
    unknown = login(client, username="absent")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert COOKIE_NAME not in client.cookies


def test_malformed_login_does_not_echo_password(auth_api):
    client, _, _ = auth_api
    response = login(client, password="secret" * 30)
    assert response.status_code == 422
    assert "secret" not in response.text


def test_invalid_and_expired_sessions(auth_api):
    client, engine, _ = auth_api
    client.cookies.set(COOKIE_NAME, "invalid")
    assert client.get("/auth/me").status_code == 401
    client.cookies.clear()
    assert login(client).status_code == 200
    with Session(engine) as session:
        stored = session.exec(select(AuthSession)).one()
        stored.expires_at = int(time.time()) - 1
        session.add(stored)
        session.commit()
    assert client.get("/articles").status_code == 401
    assert client.get("/", follow_redirects=False).status_code == 303
    assert login(client).status_code == 200
    with Session(engine) as session:
        assert len(session.exec(select(AuthSession)).all()) == 1


def test_logout_and_replay(auth_api):
    client, engine, app = auth_api
    assert login(client).status_code == 200
    token = client.cookies.get(COOKIE_NAME)
    response = client.post("/auth/logout")
    assert response.status_code == 200
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert client.get("/auth/me").status_code == 401
    with TestClient(app, base_url=ORIGIN, cookies={COOKIE_NAME: token}) as replay:
        assert replay.get("/auth/me").status_code == 401
    with Session(engine) as session:
        assert not session.exec(select(AuthSession)).all()


def test_login_rotates_session(auth_api):
    client, _, app = auth_api
    assert login(client).status_code == 200
    previous = client.cookies.get(COOKIE_NAME)
    assert login(client).status_code == 200
    assert client.cookies.get(COOKIE_NAME) != previous
    with TestClient(app, base_url=ORIGIN, cookies={COOKIE_NAME: previous}) as replay:
        assert replay.get("/auth/me").status_code == 401


def test_viewer_permissions(auth_api):
    client, _, _ = auth_api
    assert login(client, "reader").status_code == 200
    assert client.get("/sources").status_code == 200
    assert client.get("/articles").status_code == 200
    assert client.post("/articles/1/retry").status_code == 403
    for path in ("/failures", "/sources/x/health", "/stats/summary", "/scheduler/status", "/articles/1?include_body=true",
                 "/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 403


def test_origin_validation(auth_api):
    client, _, _ = auth_api
    credentials = {"username": "admin", "password": PASSWORD}
    assert client.post("/auth/login", json=credentials, headers={"Origin": "https://other.test"}).status_code == 403
    assert login(client).status_code == 200
    assert client.post("/articles/1/retry", headers={"Origin": "https://other.test"}).status_code == 403
    assert client.post("/auth/logout", headers={"Origin": "null"}).status_code == 403
    del client.headers["Origin"]
    assert client.post("/auth/logout").status_code == 403
    assert client.get("/auth/me").status_code == 200


def test_throttle_account_attempts(auth_api):
    client, _, _ = auth_api
    for _ in range(5):
        assert login(client, password="wrong").status_code == 401
    response = login(client, "ADMIN")
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0


def test_reset_password_revokes_sessions(auth_api):
    client, engine, _ = auth_api
    assert login(client).status_code == 200
    replacement = "Replacement fixture password!"
    reset_password(engine, "admin", replacement)
    assert client.get("/auth/me").status_code == 401
    assert login(client).status_code == 401
    assert login(client, password=replacement).status_code == 200


def test_disabled_user_cannot_use_existing_session(auth_api):
    client, engine, _ = auth_api
    assert login(client).status_code == 200
    with Session(engine) as session:
        user = session.exec(select(User).where(User.username == "admin")).one()
        user.is_active = False
        session.add(user)
        session.commit()
    assert client.get("/auth/me").status_code == 401
    assert login(client).status_code == 401


@pytest.mark.parametrize("origin,secure", [("", True), ("http://example.com", False),
                                         ("http://127.0.0.1:8000", True), ("https://example.com/path", True)])
def test_invalid_auth_configuration(origin, secure):
    with pytest.raises(ValueError):
        validate_auth_settings(Settings(auth_origin=origin, auth_cookie_secure=secure))


def test_explicit_loopback_development(tmp_path):
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'dev.db'}")
    create_user(engine, "admin", PASSWORD, "admin")
    origin = "http://127.0.0.1:8000"
    settings = Settings(auth_origin=origin, auth_cookie_secure=False)
    with TestClient(create_app(engine, settings), base_url=origin, headers={"Origin": origin}) as client:
        response = login(client)
        assert response.status_code == 200
        assert "secure" not in response.headers["set-cookie"].lower()
        assert client.get("/auth/me").status_code == 200
    engine.dispose()


def test_account_validation(auth_api):
    _, engine, _ = auth_api
    with pytest.raises(ValueError):
        create_user(engine, "admin", PASSWORD, "admin")
    with pytest.raises(ValueError):
        create_user(engine, "another", "short", "viewer")
    with pytest.raises(ValueError):
        create_user(engine, "someone", PASSWORD, "superuser")


def test_limiter_ip_and_account_quotas(monkeypatch):
    from fastapi import HTTPException

    from news_scraper.auth import LoginLimiter

    clock = [0.0]
    monkeypatch.setattr("news_scraper.auth.time.monotonic", lambda: clock[0])
    limiter = LoginLimiter()
    for i in range(20):
        limiter.check("ip1", f"user{i}")
    with pytest.raises(HTTPException) as exc:
        limiter.check("ip1", "another")
    assert exc.value.status_code == 429
    for i in range(5):
        limiter.check(f"other-ip{i}", "target")
    with pytest.raises(HTTPException) as exc:
        limiter.check("new-ip", "target")
    assert exc.value.status_code == 429
    clock[0] = 301
    limiter.check("ip1", "target")


def test_cli_user_creation_and_reset(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from news_scraper.cli import cmd_user
    from news_scraper.settings import get_settings

    database_url = f"sqlite:///{tmp_path / 'cli.db'}"
    monkeypatch.setenv("NEWS_DATABASE_URL", database_url)
    get_initialized_engine(database_url).dispose()
    get_settings.cache_clear()
    try:
        monkeypatch.setattr("news_scraper.cli.getpass.getpass", lambda prompt: PASSWORD)
        assert cmd_user(Namespace(command="create-user", username="admin", role="admin")) == 0
        replacement = "New synthetic CLI password!"
        monkeypatch.setattr("news_scraper.cli.getpass.getpass", lambda prompt: replacement)
        assert cmd_user(Namespace(command="reset-password", username="admin")) == 0
        output = capsys.readouterr()
        assert PASSWORD not in output.out + output.err and replacement not in output.out + output.err
        engine = get_initialized_engine(database_url)
        with TestClient(create_app(engine, Settings(auth_origin=ORIGIN)),
                        base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
            assert login(client, password=PASSWORD).status_code == 401
            assert login(client, password=replacement).status_code == 200
        engine.dispose()
    finally:
        get_settings.cache_clear()


def test_insecure_public_bind_rejected(monkeypatch):
    from argparse import Namespace

    from news_scraper.cli import cmd_serve
    from news_scraper.settings import get_settings

    monkeypatch.setenv("NEWS_AUTH_ORIGIN", "http://127.0.0.1:8000")
    monkeypatch.setenv("NEWS_AUTH_COOKIE_SECURE", "false")
    get_settings.cache_clear()
    try:
        assert cmd_serve(Namespace(host="0.0.0.0", port=8000)) == 1
    finally:
        get_settings.cache_clear()


def test_dashboard_uses_schema_link_when_interactive_docs_disabled(tmp_path):
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'docs-disabled.db'}")
    create_user(engine, "admin", PASSWORD, "admin")
    settings = Settings(auth_origin=ORIGIN, enable_api_docs=False)
    with TestClient(create_app(engine, settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        assert login(client).status_code == 200
        assert 'href="/openapi.json"' in client.get("/").text
        assert client.get("/docs").status_code == 404
