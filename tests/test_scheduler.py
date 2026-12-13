import time

import httpx
import pytest
from apscheduler.schedulers.background import BackgroundScheduler
from sqlmodel import Session, func, select

from news_scraper.db.models import Article, ExtractionRun
from news_scraper.scheduler import build_scheduler, job_id
from news_scraper.settings import Settings, SourceConfig
from test_pipeline import build, healthy_handler  # fake publisher helpers (SYNTHETIC pages)


def two_endpoint_cfg(cfg: SourceConfig) -> SourceConfig:
    cfg = cfg.model_copy(deep=True)
    cfg.endpoints.append(type(cfg.endpoints[0])(type="sitemap", url="https://t.test/news.xml", schedule="30 * * * *"))
    cfg.endpoints.append(type(cfg.endpoints[0])(type="api", url="https://t.test/api", schedule="* * * * *"))  # not schedulable yet
    return cfg


def test_one_job_per_rss_or_sitemap_endpoint(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    cfg = two_endpoint_cfg(cfg)
    scheduler, runners = build_scheduler(engine, Settings(), {cfg.id: cfg}, scheduler=BackgroundScheduler(timezone="UTC"),
                                         fetcher_factory=lambda c: fetcher)
    assert sorted(j.id for j in scheduler.get_jobs()) == sorted(job_id(cfg, ep) for ep in cfg.endpoints[:2])


def test_disabled_sources_get_no_jobs(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    cfg.enabled = False
    scheduler, runners = build_scheduler(engine, Settings(), {cfg.id: cfg}, scheduler=BackgroundScheduler(timezone="UTC"))
    assert scheduler.get_jobs() == [] and runners == {}


def test_bad_cron_string_names_the_source(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    cfg.endpoints[0].schedule = "every hour please"
    with pytest.raises(ValueError, match="'t'.*every hour please"):
        build_scheduler(engine, Settings(), {cfg.id: cfg}, scheduler=BackgroundScheduler(timezone="UTC"))


def test_jobs_are_scheduled_not_paused(tmp_path):
    """Regression guard: APScheduler creates a job PAUSED if next_run_time=None is passed explicitly."""
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    scheduler, _ = build_scheduler(engine, Settings(), {cfg.id: cfg}, scheduler=BackgroundScheduler(timezone="UTC"),
                                   fetcher_factory=lambda c: fetcher)
    scheduler.start()
    try:
        job = scheduler.get_jobs()[0]
        assert job.next_run_time is not None
        assert job.next_run_time.minute == 0 or job.next_run_time.minute == 1  # hourly "0 * * * *" (+ up to 60s jitter)
    finally:
        scheduler.shutdown(wait=False)


def test_jitter_is_really_applied_to_the_trigger(tmp_path):
    """Regression guard: APScheduler ignores add_job(jitter=...) when given a trigger object."""
    from datetime import datetime, timezone

    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    scheduler, _ = build_scheduler(engine, Settings(scheduler_jitter_seconds=60), {cfg.id: cfg},
                                   scheduler=BackgroundScheduler(timezone="UTC"), fetcher_factory=lambda c: fetcher)
    trigger = scheduler.get_jobs()[0].trigger
    assert trigger.jitter == 60
    now = datetime(2026, 12, 13, 10, 30, tzinfo=timezone.utc)
    offsets = {(trigger.get_next_fire_time(None, now) - datetime(2026, 12, 13, 11, 0, tzinfo=timezone.utc)).total_seconds()
               for _ in range(40)}
    assert all(0 <= o <= 60 for o in offsets) and len(offsets) > 1  # spread out, never before the hour


def test_run_now_executes_the_job_through_the_real_scheduler(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    scheduler, _ = build_scheduler(engine, Settings(scheduler_jitter_seconds=0), {cfg.id: cfg},
                                   scheduler=BackgroundScheduler(timezone="UTC"), run_now=True,
                                   fetcher_factory=lambda c: fetcher)
    scheduler.start()
    try:
        deadline = time.time() + 15
        count = 0
        while time.time() < deadline and count < 4:
            time.sleep(0.2)
            with Session(engine) as s:
                count = s.exec(select(func.count()).select_from(Article)).one()
        assert count == 4  # 2 extracted + 1 duplicate + 1 permanent failure, same as a manual run
    finally:
        scheduler.shutdown(wait=True)


def test_scheduled_run_respects_the_per_run_limit(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    _, runners = build_scheduler(engine, Settings(scheduler_run_limit=1), {cfg.id: cfg},
                                 scheduler=BackgroundScheduler(timezone="UTC"), fetcher_factory=lambda c: fetcher)
    runners["t"].run_endpoint(cfg.endpoints[0])
    with Session(engine) as s:
        assert s.exec(select(func.count()).select_from(Article)).one() == 1


def test_jobs_of_one_source_share_one_fetcher_and_lock(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    cfg = two_endpoint_cfg(cfg)
    _, runners = build_scheduler(engine, Settings(), {cfg.id: cfg}, scheduler=BackgroundScheduler(timezone="UTC"),
                                 fetcher_factory=lambda c: fetcher)
    assert len(runners) == 1 and runners["t"].fetcher is fetcher  # one runner => one rate limit for both endpoints


def test_overlapping_run_is_skipped_not_queued(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    _, runners = build_scheduler(engine, Settings(), {cfg.id: cfg}, scheduler=BackgroundScheduler(timezone="UTC"),
                                 fetcher_factory=lambda c: fetcher)
    runner = runners["t"]
    with runner.lock:  # pretend another job of this source is mid-run
        runner.run_endpoint(cfg.endpoints[0])
    with Session(engine) as s:
        assert s.exec(select(func.count()).select_from(ExtractionRun)).one() == 0  # nothing ran


def test_a_crashing_job_does_not_raise_and_releases_the_lock(tmp_path, monkeypatch):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    _, runners = build_scheduler(engine, Settings(), {cfg.id: cfg}, scheduler=BackgroundScheduler(timezone="UTC"),
                                 fetcher_factory=lambda c: fetcher)

    def boom(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr("news_scraper.scheduler.run_source", boom)
    runners["t"].run_endpoint(cfg.endpoints[0])  # must not raise
    assert runners["t"].lock.acquire(blocking=False)  # and the lock is free again
