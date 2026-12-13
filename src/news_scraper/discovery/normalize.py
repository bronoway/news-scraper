"""URL normalization, hashing and date-parsing helpers."""
import hashlib
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING = {"fbclid", "gclid", "mc_cid", "mc_eid", "igshid", "ref"}
_DEFAULT_PORTS = {("http", 80), ("https", 443)}


def normalize_url(url: str) -> str:
    """Lowercase host, drop fragment/default port/tracking params, sort query, strip trailing slash."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"Unsupported URL: {url!r}")
    host = parts.hostname.lower()
    netloc = host if (scheme, parts.port) in _DEFAULT_PORTS or parts.port is None else f"{host}:{parts.port}"
    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING
    )
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit((scheme, netloc, path, urlencode(query), ""))


def add_unseen_url(url: str, seen: set[str]) -> bool:
    try:
        key = normalize_url(url)
    except ValueError:
        return False
    if key in seen:
        return False
    seen.add(key)
    return True


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().casefold()


def content_hash(title: str, body: str) -> str:
    """Hash of normalized title + body (a matching title alone is never enough)."""
    return sha256_hex(normalize_text(title) + "\n" + normalize_text(body))


def parse_iso_datetime(value: str | None) -> datetime | None:
    """ISO-8601 string -> timezone-aware datetime. Naive values are ASSUMED to be UTC. None if unparsable."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
