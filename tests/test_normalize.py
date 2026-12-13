import pytest

from news_scraper.discovery.normalize import add_unseen_url, content_hash, normalize_url


def test_strips_tracking_fragment_and_trailing_slash():
    assert normalize_url("HTTPS://Ex.com:443/a/b/?utm_source=x&id=1#top") == "https://ex.com/a/b?id=1"


def test_query_order_is_irrelevant():
    assert normalize_url("https://ex.com/a?b=2&a=1") == normalize_url("https://ex.com/a?a=1&b=2")


def test_rejects_non_http():
    with pytest.raises(ValueError):
        normalize_url("ftp://ex.com/a")


def test_content_hash_ignores_whitespace_and_case():
    assert content_hash("Hello  World", "Body\ntext") == content_hash("hello world", "body text")


def test_add_unseen_url_normalizes_and_rejects_duplicates():
    seen = set()
    assert add_unseen_url("https://EX.com/a/?utm_source=x", seen)
    assert not add_unseen_url("https://ex.com/a", seen)
    assert seen == {"https://ex.com/a"}


def test_add_unseen_url_rejects_invalid_urls():
    seen = set()
    assert not add_unseen_url("ftp://ex.com/a", seen)
    assert not add_unseen_url("https://ex.com:invalid/a", seen)
    assert not seen
