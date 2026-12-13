"""Orchestrates one run for one source: discover -> fetch -> extract -> validate -> dedupe -> store.

Every stage writes a row to `extraction_runs`, which is what the health metrics are computed from.
"""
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

from news_scraper.db.models import Article, ArticleRawHtml, ExtractionRun, Source, SourceEndpoint, utcnow
from news_scraper.db.queries import get_source_by_slug
from news_scraper.discovery.normalize import content_hash, normalize_url, parse_iso_datetime, sha256_hex
from news_scraper.discovery.rss import DiscoveredUrl, parse_feed
from news_scraper.discovery.sitemap import newest_first, parse_sitemap
from news_scraper.extraction.trafilatura_extractor import extract_article
from news_scraper.fetching.http_client import FetchError, PoliteFetcher
from news_scraper.pipeline.dedupe import find_duplicate, url_seen
from news_scraper.pipeline.validate import completeness, validate_article
from news_scraper.settings import EndpointConfig, Settings, SourceConfig

log = logging.getLogger(__name__)

MAX_CHILD_SITEMAPS = 3  # how many entries of a sitemap *index* we follow (newest first), one level deep only


@dataclass
class RunStats:
    discovered: int = 0
    skipped_seen: int = 0
    extracted: int = 0
    needs_review: int = 0
    extraction_failed: int = 0
    duplicates: int = 0
    fetch_failed: int = 0
    retries: int = 0
    discovery_failed: int = 0
    unhandled_errors: int = 0


@dataclass
class RunContext:
    run_id: str
    cfg: SourceConfig
    source_id: int
    stats: RunStats
    attempted: set[str]  # url hashes handled in this run (an article can be in both the feed and the sitemap)

    def row(self, url: str | None, stage: str, status: str, t0: float | None = None,
            error_class: str | None = None, message: str | None = None) -> ExtractionRun:
        return ExtractionRun(run_id=self.run_id, source_id=self.source_id, url=url, stage=stage, status=status,
                             error_class=error_class, error_message=message[:500] if message else None,
                             duration_ms=_ms(t0) if t0 is not None else None)


def _ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


def _fail(run_id: str, source: str, url: str, stage: str, error_class: str, detail: str, t0: float) -> None:
    log.warning("stage_failed", extra={"run_id": run_id, "source": source, "url": url, "stage": stage,
                                       "error_class": error_class, "detail": detail, "duration_ms": _ms(t0)})


def _retry_rows(ctx: RunContext, fetcher: PoliteFetcher, url: str, stage: str) -> list[ExtractionRun]:
    errors = fetcher.drain_retries()
    ctx.stats.retries += len(errors)
    return [ctx.row(url, stage, "retry", error_class=e) for e in errors]


def _pick_canonical(raw: str | None, allowed: list[str]) -> str | None:
    if not raw:
        return None
    try:
        norm = normalize_url(raw)
    except ValueError:
        return None
    return norm if (urlsplit(norm).hostname or "") in {d.lower() for d in allowed} else None


def _sync_source(session: Session, cfg: SourceConfig) -> tuple[Source, dict[tuple[str, str], SourceEndpoint]]:
    """Mirror the YAML config into the DB so articles have a source row to point at."""
    row = get_source_by_slug(session, cfg.id)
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
    endpoints = {(e.endpoint_type, e.url): e for e in
                 session.exec(select(SourceEndpoint).where(SourceEndpoint.source_id == row.id)).all()}
    return row, endpoints


def _read_endpoint(fetcher: PoliteFetcher, ep: EndpointConfig) -> list[DiscoveredUrl]:
    content = fetcher.get(ep.url).content
    if ep.type == "rss":
        return parse_feed(content)
    parsed = parse_sitemap(content)  # sitemap (ValueError if it is not one)
    items = list(parsed.urls)
    for child in parsed.children[:MAX_CHILD_SITEMAPS]:  # sitemap index: follow the newest few, one level only
        items.extend(parse_sitemap(fetcher.get(child).content).urls)
    return newest_first(items)


def _discover(session: Session, fetcher: PoliteFetcher, ctx: RunContext,
              endpoints: dict[tuple[str, str], SourceEndpoint],
              only: list[EndpointConfig] | None = None) -> list[DiscoveredUrl]:
    found: list[DiscoveredUrl] = []
    for ep in (only if only is not None else ctx.cfg.endpoints):
        if ep.type not in ("rss", "sitemap"):  # API / category discovery is not built yet
            log.info("endpoint_skipped", extra={"run_id": ctx.run_id, "source": ctx.cfg.id, "stage": "discovery", "detail": ep.type})
            continue
        row = endpoints.get((ep.type, ep.url))
        if row:
            row.last_attempt_at = utcnow()
        t0 = time.perf_counter()
        items: list[DiscoveredUrl] | None = None
        try:
            items = _read_endpoint(fetcher, ep)
        except FetchError as exc:
            error_class, message = exc.error_class, str(exc)
        except ValueError as exc:  # feed / sitemap that cannot be parsed
            error_class, message = "ParseError", str(exc)
        for r in _retry_rows(ctx, fetcher, ep.url, "discovery"):
            session.add(r)
        if items is None:
            ctx.stats.discovery_failed += 1
            if row:
                row.consecutive_failures += 1
            session.add(ctx.row(ep.url, "discovery", "failed", t0, error_class, message))
            _fail(ctx.run_id, ctx.cfg.id, ep.url, "discovery", error_class, message, t0)
        else:
            if row:
                row.last_success_at, row.consecutive_failures = utcnow(), 0
            session.add(ctx.row(ep.url, "discovery", "success", t0))
            log.info("discovery_done", extra={"run_id": ctx.run_id, "source": ctx.cfg.id, "stage": "discovery",
                                              "url": ep.url, "count": len(items), "duration_ms": _ms(t0)})
            found.extend(items)
        if row:
            session.add(row)
        session.commit()
    return found


def _process_item(session: Session, fetcher: PoliteFetcher, ctx: RunContext, item: DiscoveredUrl) -> bool:
    """Returns True if a fetch was attempted (used to apply --limit to *new* work only)."""
    cfg, stats = ctx.cfg, ctx.stats
    try:
        normalized = normalize_url(item.url)
    except ValueError as exc:
        t0 = time.perf_counter()
        _fail(ctx.run_id, cfg.id, item.url, "discovery", type(exc).__name__, str(exc), t0)
        session.add(ctx.row(item.url, "discovery", "failed", t0, type(exc).__name__, str(exc)))
        session.commit()
        return False
    url_hash = sha256_hex(normalized)
    if url_hash in ctx.attempted or url_seen(session, ctx.source_id, url_hash):
        stats.skipped_seen += 1
        return False
    ctx.attempted.add(url_hash)

    rows: list[ExtractionRun] = []

    # ---- fetch (retries with backoff happen inside the fetcher) ----
    t0 = time.perf_counter()
    try:
        response = fetcher.get(item.url)
    except FetchError as exc:
        rows += _retry_rows(ctx, fetcher, item.url, "fetch")
        rows.append(ctx.row(item.url, "fetch", "failed", t0, exc.error_class, f"{exc} (attempts: {exc.attempts})"))
        stats.fetch_failed += 1
        _fail(ctx.run_id, cfg.id, item.url, "fetch", exc.error_class, str(exc), t0)
        article_id = None
        if exc.permanent:  # remember permanent failures; transient ones are retried next run
            failed = Article(source_id=ctx.source_id, source_url=item.url, url_hash=url_hash, publisher=cfg.name,
                             discovered_via=item.via, status="failed", failure_reason=exc.error_class)
            session.add(failed)
            session.flush()
            article_id = failed.id
        for r in rows:
            r.article_id = article_id
            session.add(r)
        session.commit()
        return True
    rows += _retry_rows(ctx, fetcher, item.url, "fetch")
    rows.append(ctx.row(item.url, "fetch", "success", t0))
    html = response.text
    try:  # after redirects the final URL can differ from the feed's link; it is the better canonical fallback
        final_url = normalize_url(str(response.url))
    except ValueError:
        final_url = normalized

    article = Article(source_id=ctx.source_id, source_url=item.url, url_hash=url_hash, publisher=cfg.name,
                      discovered_via=item.via, retrieved_at=utcnow(), extraction_method="trafilatura",
                      language=cfg.language, status="extraction_failed", failure_reason="NoContentExtracted")

    # ---- extract ----
    t0 = time.perf_counter()
    result, error_class = None, "NoContentExtracted"
    try:
        result = extract_article(html, item.url)
    except Exception as exc:  # extractor bugs must not kill the run
        error_class = type(exc).__name__
        _fail(ctx.run_id, cfg.id, item.url, "extract", error_class, str(exc), t0)
    if result is None:
        article.failure_reason = error_class
        rows.append(ctx.row(item.url, "extract", "failed", t0, error_class))
    else:
        rows.append(ctx.row(item.url, "extract", "success", t0))
        published_at = parse_iso_datetime(result.published_raw) or item.published_at  # feed/sitemap date as fallback
        canonical = _pick_canonical(result.canonical_url, cfg.access.allowed_domains)
        article.title, article.body_text = result.title or None, result.body or None
        article.body_char_count = len(result.body)
        article.authors_json = json.dumps(result.authors)
        article.published_at, article.published_at_missing = published_at, published_at is None
        article.canonical_url, article.canonical_missing = canonical or final_url, canonical is None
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
        rows.append(ctx.row(item.url, "validate", "success" if outcome.status == "extracted" else "failed", t0,
                            outcome.failure_reason, outcome.status))
        if outcome.status != "extracted":
            _fail(ctx.run_id, cfg.id, item.url, "validate", outcome.failure_reason or "", outcome.status, t0)

        # ---- dedupe ----
        if article.status in ("extracted", "needs_review"):
            t0 = time.perf_counter()
            dup = find_duplicate(session, article.canonical_url, article.content_hash)
            if dup:
                article.status, article.failure_reason = "duplicate", f"duplicate_{dup[0]}_of_{dup[1]}"
                rows.append(ctx.row(item.url, "dedupe", "skipped", t0, f"duplicate_{dup[0]}", article.failure_reason))
                log.info("duplicate_found", extra={"run_id": ctx.run_id, "source": cfg.id, "url": item.url,
                                                   "stage": "dedupe", "detail": article.failure_reason})
            else:
                rows.append(ctx.row(item.url, "dedupe", "success", t0))

    # ---- store (article + raw HTML so we can re-extract without refetching) ----
    t0 = time.perf_counter()
    status = article.status
    session.add(article)
    session.flush()
    session.add(ArticleRawHtml(article_id=article.id, html_sha256=sha256_hex(html),
                               html_gzip=gzip.compress(html.encode("utf-8")), stored_at=utcnow()))
    rows.append(ctx.row(item.url, "store", "success", t0))
    for r in rows:
        r.article_id = article.id
        session.add(r)
    session.commit()

    counter = {"extracted": "extracted", "needs_review": "needs_review",
               "extraction_failed": "extraction_failed", "duplicate": "duplicates"}[status]
    setattr(stats, counter, getattr(stats, counter) + 1)
    log.info("article_stored", extra={"run_id": ctx.run_id, "source": cfg.id, "url": item.url, "stage": "store",
                                      "status": status, "duration_ms": _ms(t0)})
    return True


def run_source(engine: Engine, settings: Settings, cfg: SourceConfig, limit: int | None = None,
               fetcher: PoliteFetcher | None = None, endpoints: list[EndpointConfig] | None = None) -> RunStats:
    """`endpoints` restricts discovery to those endpoints (the scheduler runs one endpoint per job)."""
    run_id = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}-{cfg.id}"
    stats = RunStats()
    own_fetcher = fetcher is None  # tests inject a fetcher backed by a fake transport
    fetcher = fetcher or PoliteFetcher(settings, cfg.access)
    try:
        with Session(engine) as session:
            source, ep_rows = _sync_source(session, cfg)
            ctx = RunContext(run_id=run_id, cfg=cfg, source_id=source.id, stats=stats, attempted=set())
            items = _discover(session, fetcher, ctx, ep_rows, only=endpoints)
            stats.discovered = len(items)
            fetched = 0
            for item in items:
                if limit is not None and fetched >= limit:
                    break
                try:
                    if _process_item(session, fetcher, ctx, item):
                        fetched += 1
                except Exception as exc:  # one bad article must never abort the whole run
                    session.rollback()
                    stats.unhandled_errors += 1
                    fetched += 1  # count it against --limit: a request may already have gone out
                    _fail(run_id, cfg.id, item.url, "pipeline", type(exc).__name__, str(exc), time.perf_counter())
    finally:
        if own_fetcher:
            fetcher.close()
    log.info("run_finished", extra={"run_id": run_id, "source": cfg.id, **asdict(stats)})
    return stats
