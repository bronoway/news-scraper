"""RSS/Atom discovery. Parses bytes we already fetched politely (feedparser never touches the network here)."""
from dataclasses import dataclass
from datetime import datetime, timezone

import feedparser

from news_scraper.discovery.normalize import normalize_url


@dataclass(frozen=True)
class DiscoveredUrl:
    url: str
    title: str | None
    published_at: datetime | None  # from the feed/sitemap; used only as a fallback date
    via: str = "rss"  # rss | sitemap


def parse_feed(content: bytes) -> list[DiscoveredUrl]:
    feed = feedparser.parse(content)
    # feedparser never raises on garbage. A real feed always reports a version (e.g. 'rss20'), even with
    # zero items; HTML error pages and empty bodies report none (checked against feedparser's actual output).
    if not feed.get("version"):
        raise ValueError(f"Not a valid feed: {feed.get('bozo_exception') or 'no feed version found'!r}")
    found: list[DiscoveredUrl] = []
    seen: set[str] = set()
    for entry in feed.entries:
        link = entry.get("link")
        if not link:
            continue
        try:
            key = normalize_url(link)
        except ValueError:
            continue
        if key in seen:  # same article twice inside one feed
            continue
        seen.add(key)
        parsed = entry.get("published_parsed") or entry.get("updated_parsed")
        published = datetime(*parsed[:6], tzinfo=timezone.utc) if parsed else None  # feedparser gives UTC
        found.append(DiscoveredUrl(url=link, title=entry.get("title"), published_at=published))
    return found
