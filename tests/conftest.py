import pytest
from sqlmodel import Session, create_engine

from news_scraper.db.models import Source
from news_scraper.db.session import init_db


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(engine)
    with Session(engine) as s:
        s.add(Source(slug="t", name="T News", homepage_url="https://t.test", language="en"))
        s.commit()
        yield s