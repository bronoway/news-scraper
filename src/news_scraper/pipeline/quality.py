"""Read-only source quality reports based on stored pipeline events and articles."""
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func
from sqlmodel import Session, select

from news_scraper.db.models import Article, ExtractionRun, Source, utcnow
from news_scraper.pipeline.health import Rate, SourceHealth, compute_health
from news_scraper.settings import SourceConfig


def _rate(rate: Rate) -> dict:
    return {"num": rate.num, "den": rate.den,
            "pct": round(rate.value * 100, 1) if rate.value is not None else None}


def _utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _has_authors(raw: str) -> bool:
    try:
        authors = json.loads(raw)
    except (TypeError, ValueError):
        return False
    return isinstance(authors, list) and any(isinstance(a, str) and a.strip() for a in authors)


def _article_quality(session: Session, source_id: int, since: datetime, now: datetime) -> tuple[dict, dict]:
    # Counts describe current statuses of articles discovered in the window.
    statuses = dict(session.exec(
        select(Article.status, func.count())
        .where(Article.source_id == source_id, Article.discovered_at >= since, Article.discovered_at <= now)
        .group_by(Article.status)
    ).all())
    # Metadata coverage is measured only for valid articles retrieved in the window.
    rows = session.exec(
        select(Article.title, Article.authors_json, Article.published_at, Article.lead_image_url)
        .where(Article.source_id == source_id, Article.status == "extracted",
               Article.retrieved_at >= since, Article.retrieved_at <= now)
    )
    counts = dict.fromkeys(("title", "authors", "publication_date", "image"), 0)
    total = 0
    for title, authors, date, image in rows:
        total += 1
        counts["title"] += bool(title and title.strip())
        counts["authors"] += _has_authors(authors)
        counts["publication_date"] += date is not None
        counts["image"] += bool(image and image.strip())
    return statuses, {name: _rate(Rate(count, total)) for name, count in counts.items()}


def build_quality_report(session: Session, configs: dict[str, SourceConfig], days: int = 1,
                         now: datetime | None = None) -> dict:
    """Include configured sources even before collection, and historical sources."""
    if not 1 <= days <= 90:
        raise ValueError("Report window must be between 1 and 90 days")
    now = now or utcnow()
    since = now - timedelta(days=days)
    stored = {source.slug: source for source in session.exec(select(Source))}
    sources = []
    for slug in sorted(configs.keys() | stored.keys()):
        cfg, source = configs.get(slug), stored.get(slug)
        health = compute_health(session, slug, days, now) if source else SourceHealth(
            slug, days, "no_data", ["source has not been collected yet"])
        if source:
            statuses, metadata = _article_quality(session, source.id, since, now)
            failures = dict(session.exec(
                select(ExtractionRun.stage, func.count())
                .where(ExtractionRun.source_id == source.id, ExtractionRun.status == "failed",
                       ExtractionRun.created_at >= since, ExtractionRun.created_at <= now)
                .group_by(ExtractionRun.stage)
            ).all())
        else:
            statuses, failures = {}, {}
            metadata = {name: _rate(Rate(0, 0)) for name in ("title", "authors", "publication_date", "image")}
        sources.append({
            "source": slug,
            "name": cfg.name if cfg else source.name,
            "configured_enabled": cfg.enabled if cfg else None,
            "status": health.status,
            "reasons": health.reasons,
            "rates": {name: _rate(getattr(health, name)) for name in (
                "discovery_success", "fetch_success", "extraction_success", "validation_pass", "duplicate_rate")},
            "articles_discovered": sum(statuses.values()),
            "articles_by_status": statuses,
            "failed_stage_events": sum(failures.values()),
            "failures_by_stage": failures,
            "retries": health.retries,
            "metadata": metadata,
            "last_valid_article_at": _utc(health.last_success_at),
            "hours_since_success": round(health.hours_since_success, 1) if health.hours_since_success is not None else None,
        })
    return {"generated_at": _utc(now), "window_start": _utc(since), "window_days": days, "sources": sources}


def format_quality_report(report: dict) -> str:
    def rate_text(rate: dict) -> str:
        return f"{rate['num']}/{rate['den']} ({rate['pct']}%)" if rate["den"] else "N/A (0 observations)"

    lines = [f"Source quality report: {report['generated_at']}",
             f"Window: {report['window_start']} to {report['generated_at']} ({report['window_days']} day(s))"]
    for source in report["sources"]:
        config = {True: "enabled", False: "disabled", None: "not configured"}[source["configured_enabled"]]
        lines += ["", f"{source['name']} [{source['source']}] — {config}; health: {source['status']}",
                  f"  Articles discovered: {source['articles_discovered']}",
                  f"  Article statuses: {source['articles_by_status']}",
                  f"  Failed stage events: {source['failed_stage_events']} {source['failures_by_stage']}",
                  f"  Retries: {source['retries']}"]
        for label, rate in source["rates"].items():
            lines.append(f"  {label.replace('_', ' ')}: {rate_text(rate)}")
        for label, rate in source["metadata"].items():
            lines.append(f"  Metadata {label.replace('_', ' ')}: {rate_text(rate)}")
        lines.append(f"  Last valid article: {source['last_valid_article_at'] or 'N/A'}")
        hours = source["hours_since_success"]
        lines.append(f"  Hours since valid article: {hours if hours is not None else 'N/A'}")
        lines.extend(f"  Health reason: {reason}" for reason in source["reasons"])
    if not report["sources"]:
        lines.append("No configured or stored sources.")
    return "\n".join(lines)
