import pytest

from news_scraper.discovery.normalize import content_hash, normalize_url


def test_strips_tracking_fragment_and_trailing_slash():
    assert normalize_url("HTTPS://Ex.com:443/a/b/?utm_source=x&id=1#top") == "https://ex.com/a/b?id=1"


def test_query_order_is_irrelevant():
    assert normalize_url("https://ex.com/a?b=2&a=1") == normalize_url("https://ex.com/a?a=1&b=2")


def test_rejects_non_http():
    with pytest.raises(ValueError):
        normalize_url("ftp://ex.com/a")


def test_content_hash_ignores_whitespace_and_case():
    assert content_hash("Hello  World", "Body\ntext") == content_hash("hello world", "body text")