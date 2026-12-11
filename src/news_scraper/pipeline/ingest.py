"""Orchestrates one run for one source: discover -> fetch -> extract -> validate -> dedupe -> store."""
from __future__ import annotations

import gzip
import json
import logging
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from news_scraper.db.models import Article, ArticleRawHtml, Source, SourceEndpoint, utcnow
from news_scraper.discovery.normalize import content_hash, normalize_url, sha256_hex
from news_scraper.discovery.rss import DiscoveredUrl, parse_feed
from news_scraper.extraction.trafilatura_extractor import extract_article
from news_scraper.fetching.http_client import FetchError, PoliteFetcher
from news_scraper.pipeline.dedupe import find_duplicate, url_seen
from news_scraper.pipeline.validate import completeness, validate_article
from news_scraper.settings import Settings, SourceConfig

log = logging.getLogger(__name__)


@dataclass
class RunStats:
    discovered: int = 0
    skipped_seen: int = 0
    extracted: int = 0
    needs_review: int = 0
    extraction_failed: int = 0
    duplicates: int = 0
    fetch_failed: int = 0


def _ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


def _fail(run_id: str, source: str, url: str, stage: str, error_class: str, detail: str, t0: float) -> None:
    log.warning("stage_failed", extra={"run_id": run_id, "source": source, "url": url, "stage": stage,
                                       "error_class": error_class, "detail": detail, "duration_ms": _ms(t0)})


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)  # assumption: naive dates are UTC


def _pick_canonical(raw: str | None, allowed: list[str]) -> str | None:
    if not raw:
        return None
    try:
        norm = normalize_url(raw)
    except ValueError:
        return None
    return norm if (urlsplit(norm).hostname or "") in {d.lower() for d in allowed} else None


def _sync_source(session: Session, cfg: SourceConfig) -> Source:
    """Mirror the YAML config into the DB so articles have a source row to point at."""
    row = session.exec(select(Source).where(Source.slug == cfg.id)).first()
    if row is None:
        row = Source(slug=cfg.id, name=cfg.name, homepage_url=cfg.homepage_url,
                     language=cfg.language, country=cfg.country, is_active=cfg.enabled)
    else:
        row.name, row.homepage_url, row.language = cfg.name, cfg.homepage_url, cfg.language
        row.country, row.is_active, row.updated_at = cfg.country, cfg.enabled, utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    for ep in cfg.endpoints:
        exists = session.exec(select(SourceEndpoint).where(
            SourceEndpoint.source_id == row.id, SourceEndpoint.endpoint_type == ep.type,
            SourceEndpoint.url == ep.url)).first()
        if not exists:
            session.add(SourceEndpoint(source_id=row.id, endpoint_type=ep.type, url=ep.url, schedule_cron=ep.schedule))
    session.commit()
    return row


def _discover(fetcher: PoliteFetcher, cfg: SourceConfig, run_id: str) -> list[DiscoveredUrl]:
    found: list[DiscoveredUrl] = []
    for ep in cfg.endpoints:
        if ep.type != "rss":  # sitemaps etc. arrive in Milestone 2
            log.info("endpoint_skipped", extra={"run_id": run_id, "source": cfg.id, "stage": "discovery", "detail": ep.type})
            continue
        t0 = time.perf_counter()
        try:
            items = parse_feed(fetcher.get(ep.url).content)
        except FetchError as exc:
            _fail(run_id, cfg.id, ep.url, "discovery", exc.error_class, str(exc), t0)
            continue
        log.info("discovery_done", extra={"run_id": run_id, "source": cfg.id, "stage": "discovery",
                                          "url": ep.url, "count": len(items), "duration_ms": _ms(t0)})
        found.extend(items)
    return found


def _process_item(session: Session, fetcher: PoliteFetcher, source: Source, cfg: SourceConfig,
                  item: DiscoveredUrl, run_id: str, stats: RunStats) -> bool:
    """Returns True if a fetch was attempted (used to apply --limit to *new* work only)."""
    try:
        normalized = normalize_url(item.url)
    except ValueError as exc:
        _fail(run_id, cfg.id, item.url, "normalize", type(exc).__name__, str(exc), time.perf_counter())
        return False
    url_hash = sha256_hex(normalized)
    if url_seen(session, source.id, url_hash):
        stats.skipped_seen += 1
        return False

    # ---- fetch ----
    t0 = time.perf_counter()
    try:
        response = fetcher.get(item.url)
    except FetchError as exc:
        stats.fetch_failed += 1
        _fail(run_id, cfg.id, item.url, "fetch", exc.error_class, str(exc), t0)
        if exc.permanent:  # remember permanent failures; transient ones are retried next run
            session.add(Article(source_id=source.id, source_url=item.url, url_hash=url_hash, publisher=cfg.name,
                                discovered_via=item.via, status="failed", failure_reason=exc.error_class))
            session.commit()
        return True
    html = response.text

    article = Article(source_id=source.id, source_url=item.url, url_hash=url_hash, publisher=cfg.name,
                      discovered_via=item.via, retrieved_at=utcnow(), extraction_method="trafilatura",
                      language=cfg.language, status="extraction_failed", failure_reason="NoContentExtracted")

    # ---- extract ----
    t0 = time.perf_counter()
    result = None
    try:
        result = extract_article(html, item.url)
    except Exception as exc:  # extractor bugs must not kill the run
        article.failure_reason = type(exc).__name__
        _fail(run_id, cfg.id, item.url, "extract", type(exc).__name__, str(exc), t0)

    if result is not None:
        published_at = _parse_datetime(result.published_raw) or item.published_at  # feed date as fallback
        canonical = _pick_canonical(result.canonical_url, cfg.access.allowed_domains)
        article.title, article.body_text = result.title or None, result.body or None
        article.body_char_count = len(result.body)
        article.authors_json = json.dumps(result.authors)
        article.published_at, article.published_at_missing = published_at, published_at is None
        article.canonical_url, article.canonical_missing = canonical or normalized, canonical is None
        article.language = result.language or cfg.language
        article.lead_image_url = result.lead_image_url
        article.extraction_confidence = completeness(result.title, result.body, published_at,
                                                     result.authors, cfg.validation.min_body_chars)
        if result.title and result.body:
            article.content_hash = content_hash(result.title, result.body)

        # ---- validate ----
        t0 = time.perf_counter()
        outcome = validate_article(result.title, result.body, result.authors, cfg.name, cfg.validation)
        article.status, article.failure_reason, article.needs_review = (
            outcome.status, outcome.failure_reason, outcome.needs_review)
        if outcome.status != "extracted":
            _fail(run_id, cfg.id, item.url, "validate", outcome.failure_reason or "", outcome.status, t0)

        # ---- dedupe ----
        if article.status in ("extracted", "needs_review"):
            dup = find_duplicate(session, article.canonical_url, article.content_hash)
            if dup:
                article.status, article.failure_reason = "duplicate", f"duplicate_{dup[0]}_of_{dup[1]}"
                log.info("duplicate_found", extra={"run_id": run_id, "source": cfg.id, "url": item.url,
                                                   "stage": "dedupe", "detail": article.failure_reason})

    # ---- store (article + raw HTML so we can re-extract without refetching) ----
    session.add(article)
    session.flush()
    session.add(ArticleRawHtml(article_id=article.id, html_sha256=sha256_hex(html),
                               html_gzip=gzip.compress(html.encode("utf-8")), stored_at=utcnow()))
    session.commit()

    counter = {"extracted": "extracted", "needs_review": "needs_review",
               "extraction_failed": "extraction_failed", "duplicate": "duplicates"}[article.status]
    setattr(stats, counter, getattr(stats, counter) + 1)
    log.info("article_stored", extra={"run_id": run_id, "source": cfg.id, "url": item.url, "stage": "store",
                                      "status": article.status, "duration_ms": _ms(t0)})
    return True


def run_source(engine: Engine, settings: Settings, cfg: SourceConfig, limit: int | None = None) -> RunStats:
    run_id = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}-{cfg.id}"
    stats = RunStats()
    with Session(engine) as session, PoliteFetcher(settings, cfg.access) as fetcher:
        source = _sync_source(session, cfg)
        items = _discover(fetcher, cfg, run_id)
        stats.discovered = len(items)
        fetched = 0
        for item in items:
            if limit is not None and fetched >= limit:
                break
            if _process_item(session, fetcher, source, cfg, item, run_id, stats):
                fetched += 1
    log.info("run_finished", extra={"run_id": run_id, "source": cfg.id, **asdict(stats)})
    return stats