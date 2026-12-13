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
    """Retry a stored article, preserving the original if no replacement is stored.

    Raise LookupError for a missing article or ValueError for a non-retryable status.
    """
    own_fetcher = fetcher is None
    with Session(engine) as session:
        original_article = session.get(Article, article_id)
        if original_article is None:
            raise LookupError(f"Article {article_id} not found")
        if original_article.status not in RETRYABLE:
            raise ValueError(
                f"Article {article_id} has status {original_article.status!r}; "
                f"only {', '.join(RETRYABLE)} can be retried"
            )
        source_id, original_hash, previous_status = (
            original_article.source_id, original_article.url_hash, original_article.status
        )
        item = DiscoveredUrl(url=original_article.source_url, title=original_article.title,
                             published_at=original_article.published_at, via=original_article.discovered_via)

        # Temporarily release the unique (source_id, url_hash) key.
        original_article.url_hash = f"retired:{original_article.id}:{original_hash}"
        session.add(original_article)
        session.commit()

        run_id = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}-{cfg.id}-retry-{article_id}"
        ctx = RunContext(run_id=run_id, cfg=cfg, source_id=source_id, stats=RunStats(), attempted=set())
        fetcher = fetcher or PoliteFetcher(settings, cfg.access)
        replacement = None
        try:
            _process_item(session, fetcher, ctx, item)
            replacement = session.exec(select(Article).where(
                Article.source_id == source_id, Article.url_hash == original_hash)).first()
        except Exception:
            session.rollback()
            raise
        finally:
            if own_fetcher:
                fetcher.close()
            if replacement is None:  # nothing took its place: put the original back untouched
                restored = session.get(Article, article_id)
                restored.url_hash = original_hash
                session.add(restored)
                session.commit()

        if replacement is None:  # transient failure during the retry: the original record stays as it was
            return retry_outcome_when_unchanged(session.get(Article, article_id))

        # Preserve extraction history when removing the previous record.
        session.exec(update(ExtractionRun).where(ExtractionRun.article_id == article_id).values(article_id=None))
        raw = session.get(ArticleRawHtml, article_id)
        if raw is not None:
            session.delete(raw)
        session.delete(session.get(Article, article_id))
        session.commit()
        return {"retried": True, "previous_status": previous_status, "article_id": replacement.id,
                "status": replacement.status, "failure_reason": replacement.failure_reason}


def retry_outcome_when_unchanged(article: Article) -> dict:
    return {"retried": False, "previous_status": article.status, "article_id": article.id, "status": article.status,
            "failure_reason": article.failure_reason}
