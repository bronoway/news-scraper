import gzip
from pathlib import Path

import pytest

from news_scraper.discovery.rss import parse_feed
from news_scraper.discovery.sitemap import parse_sitemap

FIX = Path(__file__).parent / "fixtures" / "synthetic"  # SYNTHETIC fixtures, not real publisher data


def test_rss_dedupes_and_skips_items_without_link():
    items = parse_feed((FIX / "feed.xml").read_bytes())
    assert [i.url for i in items] == ["https://t.test/a/1", "https://t.test/a/2"]
    assert items[0].published_at is not None and items[0].via == "rss"


def test_rss_rejects_garbage():
    with pytest.raises(ValueError):
        parse_feed(b"<html><body>Service unavailable</body></html>")


def test_news_sitemap_newest_first_and_deduped():
    out = parse_sitemap((FIX / "news_sitemap.xml").read_bytes())
    urls = [u.url for u in out.urls]
    # tracking-param duplicate collapsed; invalid URL dropped; undated item last
    assert len(urls) == 4
    assert urls[0].startswith("https://t.test/world/2026/dec/10/newest-story")
    assert urls[1].endswith("older-story")
    assert urls[2].endswith("lastmod-only")  # falls back to <lastmod>
    assert urls[3].endswith("no-date") and out.urls[3].published_at is None
    assert all(u.via == "sitemap" and (u.published_at is None or u.published_at.tzinfo) for u in out.urls)
    assert out.urls[1].title == "Older story"


def test_sitemap_index_children_newest_first():
    out = parse_sitemap((FIX / "sitemap_index.xml").read_bytes())
    assert out.urls == []
    assert out.children == ["https://t.test/sitemaps/2026-12.xml", "https://t.test/sitemaps/2026-11.xml"]


def test_gzipped_sitemap():
    out = parse_sitemap(gzip.compress((FIX / "news_sitemap.xml").read_bytes()))
    assert len(out.urls) == 4


@pytest.mark.parametrize("bad", [b"", b"not xml", b"<html></html>", b"\x1f\x8bbroken"])
def test_invalid_sitemap_raises_value_error(bad):
    with pytest.raises(ValueError):
        parse_sitemap(bad)
