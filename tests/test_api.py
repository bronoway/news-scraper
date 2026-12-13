import pytest
from fastapi.testclient import TestClient

from news_scraper.api import create_app
from news_scraper.auth import create_user
from news_scraper.dashboard import DASHBOARD_HTML
from news_scraper.pipeline.ingest import run_source
from news_scraper.settings import Settings
from test_pipeline import build, healthy_handler


def admin_client(engine, **kwargs):
    settings = Settings(auth_origin="https://testserver")
    create_user(engine, "admin", "Synthetic test password!", "admin")
    client = TestClient(create_app(engine, settings, **kwargs), base_url=settings.auth_origin,
                        headers={"Origin": settings.auth_origin})
    assert client.post("/auth/login", json={"username": "admin", "password": "Synthetic test password!"}).status_code == 200
    return client


@pytest.fixture
def api(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    run_source(engine, Settings(), cfg, fetcher=fetcher)  # 2 extracted, 1 duplicate, 1 failed (404)
    return admin_client(engine, sources_loader=lambda: {cfg.id: cfg}, fetcher_factory=lambda c: fetcher), cfg


def test_sources_lists_health_and_status_counts(api):
    client, _ = api
    (src,) = client.get("/sources").json()
    assert src["slug"] == "t" and src["name"] == "T News"
    assert src["articles_by_status"] == {"extracted": 2, "duplicate": 1, "failed": 1}
    h = src["health"]
    assert h["status"] == "ok" and h["fetch_success"] == {"num": 3, "den": 4, "pct": 75.0}
    assert h["last_success_at"].endswith("Z") or "+00:00" in h["last_success_at"]  # explicit UTC


def test_source_health_endpoint(api):
    client, _ = api
    assert client.get("/sources/t/health").json()["status"] == "ok"
    assert client.get("/sources/nope/health").status_code == 404


def test_articles_filtering_and_paging(api):
    client, _ = api
    body = client.get("/articles").json()
    assert body["total"] == 4 and len(body["items"]) == 4 and body["items"][0]["id"] > body["items"][-1]["id"]
    assert {a["status"] for a in client.get("/articles?status=extracted").json()["items"]} == {"extracted"}
    page = client.get("/articles?limit=1&offset=1").json()
    assert page["total"] == 4 and len(page["items"]) == 1
    assert client.get("/articles?source=nope").json()["total"] == 0
    assert client.get("/articles?limit=0").status_code == 422
    assert client.get("/articles?limit=201").status_code == 422


def test_article_detail_hides_body_unless_asked(api):
    client, _ = api
    extracted = client.get("/articles?status=extracted").json()["items"][0]
    detail = client.get(f"/articles/{extracted['id']}").json()
    assert "body_text" not in detail and detail["authors"] == ["Sam Writer"] and detail["source"] == "t"
    full = client.get(f"/articles/{extracted['id']}?include_body=true").json()
    assert len(full["body_text"]) > 300
    assert client.get("/articles/9999").status_code == 404


def test_failures_lists_failed_stages_newest_first(api):
    client, _ = api
    failures = client.get("/failures").json()
    assert [(f["stage"], f["error_class"], f["source"]) for f in failures] == [("fetch", "Gone", "t")]
    assert failures[0]["url"] == "https://t.test/a/gone"
    assert client.get("/failures?source=nope").json() == []


def test_retry_endpoint_statuses(api):
    client, _ = api
    failed = client.get("/articles?status=failed").json()["items"][0]["id"]
    extracted = client.get("/articles?status=extracted").json()["items"][0]["id"]
    assert client.post(f"/articles/{extracted}/retry").status_code == 409  # not retryable
    assert client.post("/articles/9999/retry").status_code == 404
    # /a/gone still 404s at the publisher, so the retry runs, fails again and records the same outcome
    res = client.post(f"/articles/{failed}/retry")
    assert res.status_code == 200 and res.json()["status"] == "failed"


def test_retry_when_source_was_removed_from_config(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    client = admin_client(engine, sources_loader=lambda: {})
    failed = client.get("/articles?status=failed").json()["items"][0]["id"]
    assert client.post(f"/articles/{failed}/retry").status_code == 409


def test_dashboard_page_is_served_and_never_uses_innerhtml(api):
    client, _ = api
    res = client.get("/")
    assert res.status_code == 200 and "Source ledger" in res.text
    # remote text (titles, error messages) must only ever go through textContent
    assert "innerHTML" not in DASHBOARD_HTML and "insertAdjacentHTML" not in DASHBOARD_HTML
