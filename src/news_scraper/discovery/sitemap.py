"""Sitemap discovery: plain sitemaps, Google News sitemaps and sitemap indexes.

Parses bytes that were already fetched politely. Matching is by local element name, so it works
whatever namespace prefixes a publisher uses.
"""
from __future__ import annotations

import gzip
import io
from dataclasses import dataclass, field

from lxml import etree  # installed as a trafilatura dependency

from news_scraper.discovery.normalize import normalize_url, parse_iso_datetime
from news_scraper.discovery.rss import DiscoveredUrl

MAX_BYTES = 50 * 1024 * 1024  # my cap on decompressed size (zip-bomb guard)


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
    """Raises ValueError for anything that isn't a valid sitemap or sitemap index."""
    try:
        data = _maybe_gunzip(content)
        # No entity expansion and no network access: sitemaps are untrusted input.
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        root = etree.fromstring(data, parser=parser)
    except (etree.XMLSyntaxError, OSError, EOFError) as exc:  # OSError/EOFError: bad gzip
        raise ValueError(f"Invalid sitemap: {exc}") from exc

    kind = etree.QName(root).localname
    out = SitemapContent()
    if kind == "urlset":
        seen: set[str] = set()
        for el in root.xpath("./*[local-name()='url']"):
            loc = _first(el, "loc")
            if not loc:
                continue
            try:
                key = normalize_url(loc)
            except ValueError:
                continue
            if key in seen:
                continue
            seen.add(key)
            # Google News sitemaps carry <news:publication_date>; plain ones only have <lastmod>.
            when = parse_iso_datetime(_first(el, "publication_date")) or parse_iso_datetime(_first(el, "lastmod"))
            out.urls.append(DiscoveredUrl(url=loc, title=_first(el, "title"), published_at=when, via="sitemap"))
        out.urls = newest_first(out.urls)
    elif kind == "sitemapindex":
        entries = []
        for el in root.xpath("./*[local-name()='sitemap']"):
            loc = _first(el, "loc")
            if loc:
                entries.append(DiscoveredUrl(url=loc, title=None, published_at=parse_iso_datetime(_first(el, "lastmod")), via="sitemap"))
        out.children = [e.url for e in newest_first(entries)]
    else:
        raise ValueError(f"Unexpected sitemap root element: {kind!r}")
    return out
