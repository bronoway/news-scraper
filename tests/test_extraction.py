import json
from pathlib import Path

import pytest

from news_scraper.discovery.normalize import content_hash, parse_iso_datetime
from news_scraper.pipeline.validate import validate_article
from news_scraper.settings import ValidationConfig
from news_scraper.extraction.trafilatura_extractor import extract_article

# Synthetic article fixture for extraction tests.
HTML = """<html><head><title>Council approves new bike lanes | T News</title>
<link rel="canonical" href="https://t.test/news/bike-lanes"></head><body>
<nav>Home | World | Sport</nav>
<article><h1>Council approves new bike lanes</h1>
<p>The city council voted on Tuesday evening to approve a network of protected bike lanes across the downtown core.</p>
<p>Supporters said the project would reduce traffic injuries and make short trips by bicycle far more attractive for residents.</p>
<p>Opponents argued that the plan removes too many parking spaces and could hurt small businesses along the main avenue.</p>
<p>Construction is expected to begin next spring, with the first phase covering roughly a dozen city blocks.</p>
</article><footer>Copyright T News</footer></body></html>"""


def test_extracts_title_body_canonical():
    result = extract_article(HTML, "https://t.test/news/bike-lanes?utm_source=x")
    assert result is not None
    assert "bike lanes" in result.title.lower()
    assert len(result.body) >= 300
    assert result.canonical_url == "https://t.test/news/bike-lanes"

FIXTURES = Path(__file__).parent / "fixtures/extraction"
LABELS = json.loads((FIXTURES / "labels.json").read_text(encoding="utf-8"))


def extract_fixture(label):
    return extract_article((FIXTURES / label["file"]).read_text(encoding="utf-8"), label["url"])


@pytest.mark.parametrize("label", LABELS, ids=[label["file"] for label in LABELS])
def test_labelled_extraction(label):
    result = extract_fixture(label)
    assert result is not None
    assert result.title == label["title"]
    assert result.authors == label["authors"]
    published = parse_iso_datetime(result.published_raw)
    assert (published.date().isoformat() if published else None) == label["date"]
    assert result.canonical_url == label["canonical"]
    assert result.lead_image_url == label["image"]
    for text in label["body_contains"]:
        assert text in " ".join(result.body.split())
    for text in label["body_excludes"]:
        assert text not in " ".join(result.body.split())
    outcome = validate_article(result.title, result.body, result.authors, "Fixture News", ValidationConfig())
    assert outcome.status == label["status"]


def test_labelled_duplicate_content_hash():
    for label in LABELS:
        if "duplicate_of" not in label:
            continue
        original = extract_fixture(next(item for item in LABELS if item["file"] == label["duplicate_of"]))
        repeated = extract_fixture(label)
        assert original.canonical_url != repeated.canonical_url
        assert content_hash(original.title, original.body) == content_hash(repeated.title, repeated.body)
