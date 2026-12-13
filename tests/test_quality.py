import json
import subprocess
import sys
from argparse import Namespace
from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, select

from news_scraper.cli import cmd_health_report
from news_scraper.db.models import Article, ExtractionRun, Source
from news_scraper.db.session import get_initialized_engine, get_ready_engine
from news_scraper.discovery.normalize import sha256_hex
from news_scraper.pipeline.quality import build_quality_report, format_quality_report
from news_scraper.settings import SourceConfig, get_settings

NOW = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)


def config(slug, enabled=True):
    return SourceConfig(id=slug, name=slug, homepage_url="https://example.invalid",
                        language="en", enabled=enabled, endpoints=[],
                        access={"allowed_domains": ["example.invalid"]})


def article(source_id, number, *, hours=1, status="extracted", **fields):
    defaults = dict(title="Synthetic fixture", authors_json='["Reporter"]', published_at=NOW,
                    lead_image_url="https://example.invalid/image.svg")
    defaults.update(fields)
    return Article(source_id=source_id, source_url=f"https://example.invalid/{number}",
                   url_hash=sha256_hex(str(number)), publisher="Fixture", discovered_via="rss",
                   status=status, discovered_at=NOW - timedelta(hours=hours),
                   retrieved_at=NOW - timedelta(hours=hours), **defaults)


def test_report_rates_metadata_and_window(session):
    session.add(article(1, 1))
    session.add(article(1, 2, authors_json="[]", published_at=None, lead_image_url=None))
    session.add(article(1, 3, hours=48))
    session.add(article(1, 4, status="extraction_failed"))
    for stage, status in [("fetch", "success"), ("fetch", "failed"), ("fetch", "retry"),
                          ("extract", "success"), ("validate", "failed"), ("dedupe", "skipped")]:
        session.add(ExtractionRun(source_id=1, run_id="r", stage=stage, status=status, created_at=NOW))
    session.add(ExtractionRun(source_id=1, run_id="old", stage="fetch", status="failed",
                              created_at=NOW - timedelta(days=2)))
    session.commit()
    report = build_quality_report(session, {"t": config("t")}, now=NOW)
    row = report["sources"][0]
    assert report["window_days"] == 1 and report["generated_at"] == NOW.isoformat()
    assert row["articles_by_status"] == {"extracted": 2, "extraction_failed": 1}
    assert row["articles_discovered"] == 3
    assert row["rates"]["fetch_success"] == {"num": 1, "den": 2, "pct": 50.0}
    assert row["rates"]["discovery_success"]["pct"] is None
    assert row["rates"]["duplicate_rate"]["pct"] == 100.0
    assert row["metadata"]["title"]["pct"] == 100.0
    for field in ("authors", "publication_date", "image"):
        assert row["metadata"][field] == {"num": 1, "den": 2, "pct": 50.0}
    assert row["failures_by_stage"] == {"fetch": 1, "validate": 1}
    assert row["failed_stage_events"] == 2 and row["retries"] == 1
    assert row["hours_since_success"] == 1
    assert "N/A (0 observations)" in format_quality_report(report)


def test_report_includes_uncollected_disabled_and_historical_sources(session):
    session.add(Source(slug="historical", name="Old", homepage_url="https://example.invalid",
                       language="en"))
    session.commit()
    report = build_quality_report(session, {"fresh": config("fresh"), "disabled": config("disabled", False)}, now=NOW)
    rows = {row["source"]: row for row in report["sources"]}
    assert set(rows) == {"t", "historical", "fresh", "disabled"}
    assert rows["historical"]["configured_enabled"] is None
    assert rows["disabled"]["configured_enabled"] is False
    assert rows["fresh"]["configured_enabled"] is True
    assert all(row["status"] == "no_data" and row["metadata"]["authors"]["pct"] is None for row in rows.values())


def test_report_stale_and_degraded(session):
    session.add(article(1, 1, hours=72))
    session.commit()
    row = build_quality_report(session, {}, now=NOW)["sources"][0]
    assert row["status"] == "stale" and row["hours_since_success"] == 72
    for index in range(3):
        session.add(ExtractionRun(source_id=1, run_id=f"r{index}", stage="fetch",
                                  status="failed", created_at=NOW))
    session.commit()
    row = build_quality_report(session, {}, now=NOW)["sources"][0]
    assert row["status"] == "degraded"


@pytest.mark.parametrize("days", [0, 91])
def test_invalid_report_window(session, days):
    with pytest.raises(ValueError):
        build_quality_report(session, {}, days=days)


def test_report_cli_json_without_collection(tmp_path, monkeypatch, capsys):
    db_url = f"sqlite:///{tmp_path / 'report.db'}"
    get_initialized_engine(db_url).dispose()
    monkeypatch.setenv("NEWS_DATABASE_URL", db_url)
    monkeypatch.setenv("NEWS_SOURCES_FILE", "config/sources.demo.yaml")
    monkeypatch.setenv("NEWS_EMBEDDED_SCHEDULER", "true")
    get_settings.cache_clear()
    try:
        assert cmd_health_report(Namespace(days=1, format="json")) == 0
        rows = json.loads(capsys.readouterr().out)["sources"]
        assert {row["source"] for row in rows} == {"demo-wire", "tech-bulletin", "green-journal"}
        # Test actual CLI stdout, including Alembic startup logging.
        completed = subprocess.run([sys.executable, "-m", "news_scraper.cli", "health-report", "--format", "json"],
                                   check=True, capture_output=True, text=True)
        assert len(json.loads(completed.stdout)["sources"]) == 3
        engine = get_ready_engine(db_url)
        try:
            with Session(engine) as session:
                assert not session.exec(select(Source)).all()
        finally:
            engine.dispose()
    finally:
        get_settings.cache_clear()
