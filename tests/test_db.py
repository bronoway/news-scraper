from sqlmodel import Session

from news_scraper.db.models import Source
from news_scraper.db.queries import get_source_by_slug
from news_scraper.db.session import get_initialized_engine


def test_get_source_by_slug(session):
    source = get_source_by_slug(session, "t")
    assert source is not None
    assert source.name == "T News"
    assert get_source_by_slug(session, "missing") is None


def test_get_initialized_engine(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'news.db'}"
    engine = get_initialized_engine(database_url)
    with Session(engine) as session:
        session.add(Source(slug="test", name="Test News", homepage_url="https://test.example", language="en"))
        session.commit()
    engine.dispose()

    engine = get_initialized_engine(database_url)
    with Session(engine) as session:
        assert get_source_by_slug(session, "test") is not None
    engine.dispose()
