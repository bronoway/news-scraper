"""APScheduler jobs: one job per RSS/sitemap endpoint, using the cron string from sources.yaml.

Rate limiting is per SOURCE, not per job: all jobs of a source share one PoliteFetcher (so its delay, robots
cache and crawl-delay apply across them) and one lock (so only one of them runs at a time).
"""
from __future__ import annotations

import logging
import threading

from apscheduler.schedulers.base import BaseScheduler
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.engine import Engine

from news_scraper.fetching.http_client import PoliteFetcher
from news_scraper.pipeline.ingest import run_source
from news_scraper.settings import EndpointConfig, Settings, SourceConfig

log = logging.getLogger(__name__)

SCHEDULABLE = ("rss", "sitemap")


class SourceRunner:
    """Holds the per-source state shared by that source's jobs."""

    def __init__(self, engine: Engine, settings: Settings, cfg: SourceConfig, fetcher: PoliteFetcher | None = None):
        self.engine, self.settings, self.cfg = engine, settings, cfg
        self.lock = threading.Lock()
        self._fetcher = fetcher
        if cfg.access.max_concurrency != 1:
            # PoliteFetcher keeps unsynchronised per-source state (last-request time), so it is single-threaded.
            log.warning("max_concurrency_clamped", extra={"source": cfg.id, "detail": f"{cfg.access.max_concurrency} -> 1"})

    @property
    def fetcher(self) -> PoliteFetcher:
        if self._fetcher is None:  # created lazily, then kept for the life of the process
            self._fetcher = PoliteFetcher(self.settings, self.cfg.access)
        return self._fetcher

    def run_endpoint(self, ep: EndpointConfig) -> None:
        """One scheduled run. Never raises: a crash here must not stop future runs."""
        if not self.lock.acquire(blocking=False):
            log.warning("job_skipped_busy", extra={"source": self.cfg.id, "url": ep.url,
                                                   "detail": "previous run of this source still going"})
            return
        try:
            run_source(self.engine, self.settings, self.cfg, limit=self.settings.scheduler_run_limit,
                       fetcher=self.fetcher, endpoints=[ep])
        except Exception as exc:
            log.exception("job_crashed", extra={"source": self.cfg.id, "url": ep.url, "error_class": type(exc).__name__})
        finally:
            self.lock.release()

    def close(self) -> None:
        if self._fetcher is not None:
            self._fetcher.close()


def job_id(cfg: SourceConfig, ep: EndpointConfig) -> str:
    return f"{cfg.id}|{ep.type}|{ep.url}"


def build_scheduler(engine: Engine, settings: Settings, sources: dict[str, SourceConfig],
                    scheduler: BaseScheduler | None = None, run_now: bool = False,
                    fetcher_factory=None) -> tuple[BaseScheduler, dict[str, SourceRunner]]:
    """Registers the jobs (does not start them). Raises ValueError naming the source for a bad cron string."""
    scheduler = scheduler or BlockingScheduler(timezone="UTC")
    runners: dict[str, SourceRunner] = {}
    for cfg in sources.values():
        if not cfg.enabled:
            continue
        runner = runners[cfg.id] = SourceRunner(engine, settings, cfg,
                                                fetcher=fetcher_factory(cfg) if fetcher_factory else None)
        for ep in cfg.endpoints:
            if ep.type not in SCHEDULABLE:
                continue
            try:
                trigger = CronTrigger.from_crontab(ep.schedule, timezone="UTC")  # cron strings are read as UTC
            except ValueError as exc:
                raise ValueError(f"Source {cfg.id!r}, endpoint {ep.url}: bad schedule {ep.schedule!r} ({exc})") from exc
            # Must be set on the trigger: add_job(jitter=...) is silently ignored when a trigger OBJECT is passed.
            trigger.jitter = settings.scheduler_jitter_seconds
            extra = {}
            if run_now:  # NOTE: passing next_run_time=None would create the job PAUSED, so only pass it when set
                extra["next_run_time"] = _now_utc()
            scheduler.add_job(
                runner.run_endpoint, trigger, args=[ep], id=job_id(cfg, ep), name=f"{cfg.id} {ep.type}",
                max_instances=1,  # APScheduler-level guard; the source lock above is the real rate limit
                coalesce=True,  # if several runs were missed (laptop asleep), run once, not N times
                misfire_grace_time=300,  # a run up to 5 min late still happens (my assumption)
                replace_existing=True, **extra)
    return scheduler, runners


def _now_utc():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)
