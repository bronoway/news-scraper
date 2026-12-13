from sqlmodel import Session, select

from news_scraper.db.models import Source


def get_source_by_slug(session: Session, slug: str) -> Source | None:
    return session.exec(select(Source).where(Source.slug == slug)).first()
