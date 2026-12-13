"""Manual retry of one stored article (used by POST /articles/{id}/retry)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from news_scraper.db.models import Article, ArticleRawHtml, ExtractionRun
from news_scraper.discovery.rss import DiscoveredUrl
from news_scraper.fetching.http_client import PoliteFetcher
from news_scraper.pipeline.ingest import RunContext, RunStats, _process_item
from news_scraper.settings import Settings, SourceConfig

RETRYABLE = ("failed", "extraction_failed", "needs_review")


def retry_article(engine: Engine, settings: Settings, cfg: SourceConfig, article_id: int,
                  fetcher: PoliteFetcher | None = None) -> dict:
    """Re-fetch and re-process one article.

    LookupError  -> no such article
    ValueError   -> its status is not retryable (e.g. already extracted)
    The old record is only replaced if the retry produced a new one. If the retry hit a transient error
    (nothing new was stored), the original record is left exactly as it was.
    """
    own_fetcher = fetcher is None
    with Session(engine) as session:
        old = session.get(Article, article_id)
        if old is None:
            raise LookupError(f"Article {article_id} not found")
        if old.status not in RETRYABLE:
            raise ValueError(f"Article {article_id} has status {old.status!r}; only {', '.join(RETRYABLE)} can be retried")
        source_id, original_hash, previous_status = old.source_id, old.url_hash, old.status
        item = DiscoveredUrl(url=old.source_url, title=old.title, published_at=old.published_at, via=old.discovered_via)

        # Move the old row out of the way (the (source_id, url_hash) pair is unique) while the retry runs.
        old.url_hash = f"retired:{old.id}:{original_hash}"
        session.add(old)
        session.commit()

        run_id = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}-{cfg.id}-retry-{article_id}"
        ctx = RunContext(run_id=run_id, cfg=cfg, source_id=source_id, stats=RunStats(), attempted=set())
        fetcher = fetcher or PoliteFetcher(settings, cfg.access)
        replaced = None
        try:
            _process_item(session, fetcher, ctx, item)
            replaced = session.exec(select(Article).where(
                Article.source_id == source_id, Article.url_hash == original_hash)).first()
        except Exception:
            session.rollback()
            raise
        finally:
            if own_fetcher:
                fetcher.close()
            if replaced is None:  # nothing took its place: put the original back untouched
                restored = session.get(Article, article_id)
                restored.url_hash = original_hash
                session.add(restored)
                session.commit()

        if replaced is None:  # transient failure during the retry: the original record stays as it was
            return retry_outcome_when_unchanged(session.get(Article, article_id))

        # The retry produced a new record: drop the old one (keep its history rows, unlinked).
        session.exec(update(ExtractionRun).where(ExtractionRun.article_id == article_id).values(article_id=None))
        raw = session.get(ArticleRawHtml, article_id)
        if raw is not None:
            session.delete(raw)
        session.delete(session.get(Article, article_id))
        session.commit()
        return {"retried": True, "previous_status": previous_status, "article_id": replaced.id,
                "status": replaced.status, "failure_reason": replaced.failure_reason}


def retry_outcome_when_unchanged(article: Article) -> dict:
    return {"retried": False, "previous_status": article.status, "article_id": article.id, "status": article.status,
            "failure_reason": article.failure_reason}
