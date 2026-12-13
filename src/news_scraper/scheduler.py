"""Schedule enabled RSS and sitemap endpoints with per-source rate limiting and locking."""
from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass
from datetime import datetime

from apscheduler.schedulers.base import BaseScheduler
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.engine import Engine

from news_scraper.db.models import utcnow
from news_scraper.fetching.http_client import PoliteFetcher
from news_scraper.pipeline.ingest import run_source
from news_scraper.settings import EndpointConfig, Settings, SourceConfig

log = logging.getLogger(__name__)

SCHEDULABLE = ("rss", "sitemap")


@dataclass
class EndpointRunState:
    running: bool = False
    last_started_at: datetime | None = None
    last_finished_at: datetime | None = None
    last_result: str | None = None
    last_stats: dict[str, int] | None = None
    last_error_class: str | None = None
    last_skipped_busy_at: datetime | None = None


class SourceRunner:
    """Holds the per-source state shared by that source's jobs."""

    def __init__(self, engine: Engine, settings: Settings, cfg: SourceConfig, fetcher: PoliteFetcher | None = None):
        self.engine, self.settings, self.cfg = engine, settings, cfg
        self.lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._run_states: dict[tuple[str, str], EndpointRunState] = {}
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
        """Run one endpoint without allowing a job failure to stop future runs."""
        key = (ep.type, ep.url)
        if not self.lock.acquire(blocking=False):
            with self._state_lock:
                state = self._run_states.setdefault(key, EndpointRunState())
                state.last_skipped_busy_at = utcnow()
            log.warning("job_skipped_busy", extra={"source": self.cfg.id, "url": ep.url,
                                                   "detail": "previous run of this source still going"})
            return
        with self._state_lock:
            state = self._run_states.setdefault(key, EndpointRunState())
            state.running = True
            state.last_started_at = utcnow()
        result, counts, error_class = "failed", None, None
        try:
            stats = run_source(self.engine, self.settings, self.cfg, limit=self.settings.scheduler_run_limit,
                               fetcher=self.fetcher, endpoints=[ep])
            counts = asdict(stats)
            if stats.discovery_failed and not stats.discovered:
                result = "failed"
            elif any((stats.discovery_failed, stats.fetch_failed, stats.extraction_failed,
                      stats.needs_review, stats.unhandled_errors)):
                result = "completed_with_errors"
            else:
                result = "completed"
        except Exception as exc:
            error_class = type(exc).__name__
            log.exception("job_crashed", extra={"source": self.cfg.id, "url": ep.url, "error_class": type(exc).__name__})
        finally:
            with self._state_lock:
                state.running = False
                state.last_finished_at = utcnow()
                state.last_result = result
                state.last_stats = counts
                state.last_error_class = error_class
            self.lock.release()

    def run_snapshot(self, ep: EndpointConfig) -> dict:
        """Copy the endpoint's in-process state without waiting on collection IO."""
        with self._state_lock:
            return asdict(self._run_states.get((ep.type, ep.url), EndpointRunState()))

    def close(self) -> None:
        if self._fetcher is not None:
            self._fetcher.close()
            self._fetcher = None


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
            # APScheduler ignores job-level jitter when given a trigger instance.
            trigger.jitter = settings.scheduler_jitter_seconds
            extra = {}
            if run_now:  # An explicit None would pause the job.
                extra["next_run_time"] = utcnow()
            scheduler.add_job(
                runner.run_endpoint, trigger, args=[ep], id=job_id(cfg, ep), name=f"{cfg.id} {ep.type}",
                max_instances=1,  # APScheduler-level guard; the source lock above is the real rate limit
                coalesce=True,  # Combine missed runs into one.
                misfire_grace_time=300,  # Allow runs up to five minutes late.
                replace_existing=True, **extra)
    return scheduler, runners
