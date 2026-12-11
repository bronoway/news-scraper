from sqlmodel import select

from news_scraper.db.models import Article, Source
from news_scraper.discovery.normalize import content_hash, normalize_url, sha256_hex
from news_scraper.pipeline.dedupe import find_duplicate, url_seen


def _add(session, url, canonical, title, body):
    sid = session.exec(select(Source.id)).first()
    a = Article(source_id=sid, source_url=url, url_hash=sha256_hex(normalize_url(url)), publisher="T News",
                title=title, body_text=body, canonical_url=canonical, content_hash=content_hash(title, body),
                discovered_via="rss", status="extracted")
    session.add(a)
    session.commit()
    return a


def test_url_seen(session):
    a = _add(session, "https://t.test/a?utm_source=x", "https://t.test/a", "A", "body a")
    assert url_seen(session, a.source_id, sha256_hex(normalize_url("https://t.test/a")))


def test_canonical_duplicate(session):
    a = _add(session, "https://t.test/a", "https://t.test/a", "A", "body a")
    assert find_duplicate(session, "https://t.test/a", "other-hash") == ("canonical", a.id)


def test_content_duplicate(session):
    a = _add(session, "https://t.test/a", "https://t.test/a", "A", "body a")
    assert find_duplicate(session, "https://t.test/zzz", content_hash("A", "body a")) == ("content", a.id)


def test_same_title_different_body_is_not_duplicate(session):
    _add(session, "https://t.test/a", "https://t.test/a", "Weekly Roundup", "body one")
    assert find_duplicate(session, "https://t.test/b", content_hash("Weekly Roundup", "body two")) is None