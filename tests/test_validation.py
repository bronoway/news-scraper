from news_scraper.pipeline.validate import validate_article
from news_scraper.settings import ValidationConfig

RULES = ValidationConfig()
BODY = "x" * 400


def test_ok():
    assert validate_article("Real title", BODY, [], "T News", RULES).status == "extracted"


def test_short_body_is_extraction_failed():
    out = validate_article("Real title", "short", [], "T News", RULES)
    assert (out.status, out.failure_reason) == ("extraction_failed", "LowBodyText")


def test_title_equal_to_publisher_needs_review():
    out = validate_article("t news", BODY, [], "T News", RULES)
    assert out.status == "needs_review" and out.needs_review