"""URL normalization and hashing helpers."""
import hashlib
import re
import unicodedata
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


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().casefold()


def content_hash(title: str, body: str) -> str:
    """Hash of normalized title + body (a matching title alone is never enough)."""
    return sha256_hex(normalize_text(title) + "\n" + normalize_text(body))