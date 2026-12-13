from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from news_scraper.api import _excerpt, create_app
from news_scraper.auth import create_user
from news_scraper.dashboard import DASHBOARD_HTML, WEB_ROOT
from news_scraper.db.models import Article, utcnow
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
    create_user(engine, "reader", "Synthetic reader password!", "viewer")
    with Session(engine) as session:
        article = session.exec(select(Article).where(Article.status == "extracted").order_by(Article.id.desc())).first()
        article.lead_image_url = "https://t.test/images/synthetic.jpg"
        session.add(article)
        session.commit()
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
    assert extracted["excerpt"] == detail["excerpt"] == _excerpt(full["body_text"])
    assert len(detail["excerpt"]) <= 200 and detail["excerpt"].endswith("…")
    assert detail["lead_image_url"] == extracted["lead_image_url"] == "https://t.test/images/synthetic.jpg"
    assert client.get("/articles/9999").status_code == 404


@pytest.mark.parametrize(("body", "expected"), [
    (None, None), (" \n\t ", None), ("  one\n two\tthree  ", "one two three"),
    ("a" * 200, "a" * 200), ("a" * 201, "a" * 199 + "…"), ("é" * 201, "é" * 199 + "…"),
])
def test_excerpt(body, expected):
    assert _excerpt(body) == expected


def test_headline_search_combines_filters_and_pagination(api):
    client, _ = api
    response = client.get("/articles", params={"q": "  LIBRARY  ", "source": "t", "status": "extracted", "limit": 1})
    assert response.status_code == 200
    result = response.json()
    assert result["total"] == 1 and len(result["items"]) == 1
    assert "library" in result["items"][0]["title"].lower()
    assert client.get("/articles", params={"q": "LIBRARY", "offset": 1}).json()["items"] == []
    assert client.get("/articles", params={"q": "%_"}).json()["total"] == 0
    assert client.get("/articles", params={"q": "x" * 201}).status_code == 422


def test_viewer_reads_only_safe_source_and_article_fields(api):
    client, _ = api
    assert client.post("/auth/login", json={"username": "reader", "password": "Synthetic reader password!"}).status_code == 200
    (source,) = client.get("/sources").json()
    assert source == {"slug": "t", "name": "T News", "homepage_url": "https://t.test", "is_active": True}
    extracted = client.get("/articles?status=extracted").json()["items"][0]
    detail = client.get(f"/articles/{extracted['id']}").json()
    assert detail["excerpt"] == extracted["excerpt"] and len(detail["excerpt"]) <= 200
    assert "body_text" not in detail and "failure_reason" not in detail
    assert client.get(f"/articles/{extracted['id']}?include_body=true").status_code == 403
    failed = client.get("/articles?status=failed").json()["items"][0]
    assert "failure_reason" not in failed and failed["excerpt"] is None


def test_stats_summary_counts_database_rows_and_utc_today(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    with Session(engine) as session:
        extracted = session.exec(select(Article).where(Article.status == "extracted")).all()
        extracted[0].retrieved_at = utcnow() - timedelta(days=1)
        session.add(extracted[0])
        session.commit()
    client = admin_client(engine)
    response = client.get("/stats/summary")
    assert response.status_code == 200
    stats = response.json()
    assert stats["articles_total"] == 4
    assert stats["articles_by_status"] == {"extracted": 2, "duplicate": 1, "failed": 1}
    assert stats["articles_extracted_today"] == 1
    assert stats["sources_total"] == stats["sources_active"] == 1
    assert stats["failed_stage_events"] == 1
    assert stats["generated_at"].endswith("Z") or "+00:00" in stats["generated_at"]


def test_stats_summary_empty_database(tmp_path):
    engine, _, _ = build(tmp_path, healthy_handler)
    stats = admin_client(engine).get("/stats/summary").json()
    assert stats["articles_by_status"] == {}
    for field in ("articles_total", "articles_extracted_today", "sources_total", "sources_active", "failed_stage_events"):
        assert stats[field] == 0


def test_disabled_scheduler_status_reports_persisted_discovery_only(api):
    client, cfg = api
    response = client.get("/scheduler/status")
    assert response.status_code == 200
    data = response.json()
    assert data["state"] == "disabled" and not data["enabled"] and data["jobs"] == []
    (row,) = data["discovery_history"]
    assert row["source"] == cfg.id and row["endpoint_url"] == cfg.endpoints[0].url
    assert row["last_discovery_attempt_at"] and row["last_successful_discovery_at"]
    assert row["last_discovery_attempt_at"].endswith(("Z", "+00:00"))
    assert data["generated_at"].endswith(("Z", "+00:00"))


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
    assert res.status_code == 200 and "News Desk" in res.text
    assert 'src="/assets/dashboard.js"' in res.text
    # remote text (titles, error messages) must only ever go through textContent
    assert "innerHTML" not in DASHBOARD_HTML and "insertAdjacentHTML" not in DASHBOARD_HTML
    for script in (WEB_ROOT / "assets").glob("*.js"):
        content = script.read_text(encoding="utf-8")
        assert "innerHTML" not in content and "insertAdjacentHTML" not in content
