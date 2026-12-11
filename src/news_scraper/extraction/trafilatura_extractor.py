"""First-pass extraction with trafilatura (JSON output + metadata)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from urllib.parse import urljoin

import trafilatura
from lxml import html as lxml_html  # installed as a trafilatura dependency


@dataclass
class ExtractionResult:
    title: str
    body: str
    authors: list[str] = field(default_factory=list)
    published_raw: str | None = None
    canonical_url: str | None = None
    language: str | None = None
    lead_image_url: str | None = None


def _find_canonical(html: str, page_url: str) -> str | None:
    try:
        tree = lxml_html.fromstring(html)
    except (ValueError, lxml_html.etree.ParserError):
        return None
    hrefs = tree.xpath('//link[@rel="canonical"]/@href')
    return urljoin(page_url, hrefs[0].strip()) if hrefs else None


def extract_article(html: str, url: str) -> ExtractionResult | None:
    raw = trafilatura.extract(
        html, url=url, output_format="json", with_metadata=True, include_comments=False
    )
    if not raw:
        return None
    data = json.loads(raw)
    # JSON key names should be verified against your trafilatura version (see assumptions).
    body = (data.get("text") or data.get("raw_text") or "").strip()
    authors = [a.strip() for a in (data.get("author") or "").split(";") if a.strip()]
    return ExtractionResult(
        title=(data.get("title") or "").strip(),
        body=body,
        authors=authors,
        published_raw=data.get("date"),
        canonical_url=_find_canonical(html, url),
        language=data.get("language"),
        lead_image_url=data.get("image"),
    )