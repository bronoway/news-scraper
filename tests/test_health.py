from datetime import datetime, timedelta, timezone

from news_scraper.db.models import Article, ExtractionRun, SourceEndpoint
from news_scraper.discovery.normalize import sha256_hex
from news_scraper.pipeline.health import compute_health

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)


def _run(session, stage, status, run_id="r1", hours_ago=1.0):
    session.add(ExtractionRun(run_id=run_id, source_id=1, stage=stage, status=status,
                              created_at=NOW - timedelta(hours=hours_ago)))


def _article(session, n, status="extracted", hours_ago=1.0):
    session.add(Article(source_id=1, source_url=f"https://t.test/{n}", url_hash=sha256_hex(str(n)), publisher="T News",
                        discovered_via="rss", status=status, discovered_at=NOW - timedelta(hours=hours_ago),
                        retrieved_at=NOW - timedelta(hours=hours_ago)))


def test_unknown_source(session):
    assert compute_health(session, "nope", now=NOW) is None


def test_no_data_yet(session):
    h = compute_health(session, "t", now=NOW)
    assert h.status == "no_data" and h.last_success_at is None and h.fetch_success.value is None


def test_rates_are_computed_from_stage_rows(session):
    for _ in range(9):
        _run(session, "fetch", "success")
    _run(session, "fetch", "failed")
    _run(session, "fetch", "retry")  # retries are not outcomes
    for _ in range(8):
        _run(session, "extract", "success")
    _run(session, "extract", "failed")
    _run(session, "dedupe", "skipped")
    for _ in range(3):
        _run(session, "dedupe", "success")
    _run(session, "discovery", "success")
    _article(session, 1)
    session.commit()
    h = compute_health(session, "t", now=NOW)
    assert (h.fetch_success.num, h.fetch_success.den) == (9, 10)
    assert (h.extraction_success.num, h.extraction_success.den) == (8, 9)
    assert (h.duplicate_rate.num, h.duplicate_rate.den) == (1, 4)
    assert h.retries == 1 and h.new_urls == 1 and h.status == "ok"
    assert abs(h.hours_since_success - 1.0) < 1e-6


def test_rows_outside_the_window_are_ignored(session):
    _run(session, "fetch", "failed", hours_ago=24 * 10)
    session.commit()
    assert compute_health(session, "t", days=7, now=NOW).fetch_success.den == 0


def test_stale_after_48_hours(session):
    _article(session, 1, hours_ago=49)
    session.commit()
    h = compute_health(session, "t", now=NOW)
    assert h.status == "stale"


def test_degraded_when_last_three_fetch_runs_all_failed(session):
    for i, run_id in enumerate(["r1", "r2", "r3"]):
        _run(session, "fetch", "failed", run_id=run_id, hours_ago=10 - i)
    _article(session, 1)
    session.commit()
    h = compute_health(session, "t", now=NOW)
    assert h.status == "degraded" and "no successful fetch" in h.reasons[0]


def test_not_degraded_if_one_of_last_three_runs_fetched_something(session):
    _run(session, "fetch", "failed", run_id="r1", hours_ago=10)
    _run(session, "fetch", "success", run_id="r2", hours_ago=9)
    _run(session, "fetch", "failed", run_id="r3", hours_ago=8)
    _article(session, 1)
    session.commit()
    assert compute_health(session, "t", now=NOW).status == "ok"


def test_degraded_by_consecutive_discovery_failures(session):
    session.add(SourceEndpoint(source_id=1, endpoint_type="rss", url="https://t.test/f", schedule_cron="* * * * *",
                               consecutive_failures=3))
    _article(session, 1)
    session.commit()
    assert compute_health(session, "t", now=NOW).status == "degraded"
