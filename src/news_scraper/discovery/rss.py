"""RSS and Atom parsing without network access."""
from dataclasses import dataclass
from datetime import datetime, timezone

import feedparser

from news_scraper.discovery.normalize import add_unseen_url


@dataclass(frozen=True)
class DiscoveredUrl:
    url: str
    title: str | None
    published_at: datetime | None  # from the feed/sitemap; used only as a fallback date
    via: str = "rss"  # rss | sitemap


def parse_feed(content: bytes) -> list[DiscoveredUrl]:
    feed = feedparser.parse(content)
    # Feedparser reports a version for valid feeds, including empty feeds.
    if not feed.get("version"):
        raise ValueError(f"Not a valid feed: {feed.get('bozo_exception') or 'no feed version found'!r}")
    found: list[DiscoveredUrl] = []
    seen: set[str] = set()
    for entry in feed.entries:
        link = entry.get("link")
        if not link or not add_unseen_url(link, seen):
            continue
        parsed = entry.get("published_parsed") or entry.get("updated_parsed")
        published = datetime(*parsed[:6], tzinfo=timezone.utc) if parsed else None  # feedparser gives UTC
        found.append(DiscoveredUrl(url=link, title=entry.get("title"), published_at=published))
    return found
