"""Parse XML and Google News sitemaps independently of namespace prefixes."""
from __future__ import annotations

import gzip
import io
from dataclasses import dataclass, field

from lxml import etree  # installed as a trafilatura dependency

from news_scraper.discovery.normalize import add_unseen_url, parse_iso_datetime
from news_scraper.discovery.rss import DiscoveredUrl

MAX_BYTES = 50 * 1024 * 1024  # Limit decompressed size to guard against zip bombs.


@dataclass
class SitemapContent:
    urls: list[DiscoveredUrl] = field(default_factory=list)
    children: list[str] = field(default_factory=list)  # sitemap-index entries, newest first


def newest_first(items: list[DiscoveredUrl]) -> list[DiscoveredUrl]:
    """Newest first; items without a date go last."""
    return sorted(items, key=lambda d: d.published_at.timestamp() if d.published_at else float("-inf"), reverse=True)


def _first(el, name: str) -> str | None:
    found = el.xpath(f".//*[local-name()='{name}']/text()")
    return found[0].strip() if found else None


def _maybe_gunzip(content: bytes) -> bytes:
    if content[:2] != b"\x1f\x8b":  # gzip magic bytes
        return content
    with gzip.GzipFile(fileobj=io.BytesIO(content)) as gz:
        data = gz.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Sitemap too large after decompression")
    return data


def parse_sitemap(content: bytes) -> SitemapContent:
    """Parse a sitemap or index, raising ValueError for invalid input."""
    try:
        data = _maybe_gunzip(content)
        # No entity expansion and no network access: sitemaps are untrusted input.
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        root = etree.fromstring(data, parser=parser)
    except (etree.XMLSyntaxError, OSError, EOFError) as exc:  # OSError/EOFError: bad gzip
        raise ValueError(f"Invalid sitemap: {exc}") from exc

    kind = etree.QName(root).localname
    sitemap = SitemapContent()
    if kind == "urlset":
        seen: set[str] = set()
        for el in root.xpath("./*[local-name()='url']"):
            loc = _first(el, "loc")
            if not loc or not add_unseen_url(loc, seen):
                continue
            # Google News sitemaps carry <news:publication_date>; plain ones only have <lastmod>.
            when = parse_iso_datetime(_first(el, "publication_date")) or parse_iso_datetime(_first(el, "lastmod"))
            sitemap.urls.append(DiscoveredUrl(url=loc, title=_first(el, "title"), published_at=when, via="sitemap"))
        sitemap.urls = newest_first(sitemap.urls)
    elif kind == "sitemapindex":
        entries = []
        for el in root.xpath("./*[local-name()='sitemap']"):
            loc = _first(el, "loc")
            if loc:
                entries.append(DiscoveredUrl(url=loc, title=None, published_at=parse_iso_datetime(_first(el, "lastmod")), via="sitemap"))
        sitemap.children = [e.url for e in newest_first(entries)]
    else:
        raise ValueError(f"Unexpected sitemap root element: {kind!r}")
    return sitemap
