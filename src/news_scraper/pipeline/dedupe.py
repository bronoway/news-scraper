"""Duplicate checks: URL hash (pre-fetch), then canonical URL and content hash (post-extraction)."""
from sqlmodel import Session, col, select

from news_scraper.db.models import Article

_ORIGINAL_STATUSES = ("extracted", "needs_review")  # only real articles can be "the original"


def url_seen(session: Session, source_id: int, url_hash: str) -> bool:
    stmt = select(Article.id).where(Article.source_id == source_id, Article.url_hash == url_hash)
    return session.exec(stmt).first() is not None


def find_duplicate(session: Session, canonical_url: str | None, content_hash: str | None) -> tuple[str, int] | None:
    """Return ('canonical'|'content', original_article_id) or None. Titles alone never count."""
    if canonical_url:
        hit = session.exec(select(Article.id).where(
            Article.canonical_url == canonical_url, col(Article.status).in_(_ORIGINAL_STATUSES)).limit(1)).first()
        if hit is not None:
            return "canonical", hit
    if content_hash:
        hit = session.exec(select(Article.id).where(
            Article.content_hash == content_hash, col(Article.status).in_(_ORIGINAL_STATUSES)).limit(1)).first()
        if hit is not None:
            return "content", hit
    return None