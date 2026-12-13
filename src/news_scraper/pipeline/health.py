"""Per-source health metrics, computed from the `extraction_runs` and `articles` tables."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlmodel import Session, col, select

from news_scraper.db.models import Article, ExtractionRun, SourceEndpoint, utcnow
from news_scraper.db.queries import get_source_by_slug

# Default thresholds; tune against observed source activity.
DEGRADED_AFTER = 3  # consecutive failed discovery runs, or fetch runs with zero successful fetches
STALE_AFTER_HOURS = 48  # Assumes hourly collection.


@dataclass(frozen=True)
class Rate:
    num: int
    den: int

    @property
    def value(self) -> float | None:
        return self.num / self.den if self.den else None

    def __str__(self) -> str:
        return "n/a (0 events)" if not self.den else f"{self.num}/{self.den} ({self.num / self.den:.0%})"


@dataclass
class SourceHealth:
    source: str
    days: int
    status: str  # ok | degraded | stale | no_data
    reasons: list[str] = field(default_factory=list)
    discovery_success: Rate = Rate(0, 0)
    fetch_success: Rate = Rate(0, 0)
    extraction_success: Rate = Rate(0, 0)
    validation_pass: Rate = Rate(0, 0)
    duplicate_rate: Rate = Rate(0, 0)
    new_urls: int = 0
    retries: int = 0
    last_success_at: datetime | None = None
    hours_since_success: float | None = None
    consecutive_discovery_failures: int = 0


def _recent_fetch_runs_without_success(session: Session, source_id: int, n: int) -> bool:
    """True if the last `n` runs that fetched anything had zero successful fetches."""
    stmt = (select(ExtractionRun.run_id, ExtractionRun.status)
            .where(ExtractionRun.source_id == source_id, ExtractionRun.stage == "fetch",
                   col(ExtractionRun.status).in_(("success", "failed")))
            .order_by(col(ExtractionRun.id).desc()).limit(5000))
    runs: dict[str, bool] = {}  # run_id -> had a success (insertion order = newest run first)
    for run_id, status in session.exec(stmt).all():
        runs[run_id] = runs.get(run_id, False) or status == "success"
    latest = list(runs.values())[:n]
    return len(latest) == n and not any(latest)


def compute_health(session: Session, slug: str, days: int = 7, now: datetime | None = None) -> SourceHealth | None:
    """Compute source health; return None for an unknown source. Use UTC for now."""
    src = get_source_by_slug(session, slug)
    if src is None:
        return None
    now = now or utcnow()
    since = now - timedelta(days=days)

    grouped = session.exec(
        select(ExtractionRun.stage, ExtractionRun.status, func.count())
        .where(ExtractionRun.source_id == src.id, ExtractionRun.created_at >= since)
        .group_by(ExtractionRun.stage, ExtractionRun.status)).all()
    counts = {(stage, status): n for stage, status, n in grouped}

    def stage_count(stage: str, status: str) -> int:
        return counts.get((stage, status), 0)

    def ok_rate(stage: str) -> Rate:  # successes out of (successes + failures); retries/skips are not outcomes
        return Rate(stage_count(stage, "success"), stage_count(stage, "success") + stage_count(stage, "failed"))

    new_urls = session.exec(select(func.count()).select_from(Article)
                            .where(Article.source_id == src.id, Article.discovered_at >= since)).one()
    last_success = session.exec(select(func.max(Article.retrieved_at))
                                .where(Article.source_id == src.id, Article.status == "extracted")).one()
    consecutive = session.exec(select(func.max(SourceEndpoint.consecutive_failures))
                               .where(SourceEndpoint.source_id == src.id, SourceEndpoint.is_active == True)).one() or 0  # noqa: E712

    health = SourceHealth(
        source=slug, days=days, status="ok",
        discovery_success=ok_rate("discovery"), fetch_success=ok_rate("fetch"),
        extraction_success=ok_rate("extract"), validation_pass=ok_rate("validate"),
        duplicate_rate=Rate(
            stage_count("dedupe", "skipped"),
            stage_count("dedupe", "skipped") + stage_count("dedupe", "success")
        ),
        new_urls=new_urls, retries=stage_count("fetch", "retry") + stage_count("discovery", "retry"),
        last_success_at=last_success, consecutive_discovery_failures=consecutive)
    if last_success is not None:
        health.hours_since_success = (now - last_success).total_seconds() / 3600

    if consecutive >= DEGRADED_AFTER:
        health.status = "degraded"
        health.reasons.append(f"{consecutive} consecutive failed discovery runs")
    if _recent_fetch_runs_without_success(session, src.id, DEGRADED_AFTER):
        health.status = "degraded"
        health.reasons.append(f"last {DEGRADED_AFTER} runs had no successful fetch")
    if health.status == "ok":
        if last_success is None:
            health.status = "no_data"
            health.reasons.append("no valid article stored yet")
        elif health.hours_since_success > STALE_AFTER_HOURS:
            health.status = "stale"
            health.reasons.append(f"no valid article for {health.hours_since_success:.0f}h (limit {STALE_AFTER_HOURS}h)")
    return health
