"""Field-quality rules applied after extraction."""
from dataclasses import dataclass
from datetime import datetime

from news_scraper.settings import ValidationConfig


@dataclass(frozen=True)
class ValidationOutcome:
    status: str  # extracted | needs_review | extraction_failed
    failure_reason: str | None
    needs_review: bool


def completeness(title: str | None, body: str | None, published_at: datetime | None,
                 authors: list[str], min_body_chars: int) -> float:
    """Fraction of quality checks passed; not a statistical probability."""
    present = [bool((title or "").strip()), len((body or "").strip()) >= min_body_chars,
               published_at is not None, bool(authors)]
    return sum(present) / 4


def validate_article(title: str | None, body: str | None, authors: list[str], publisher: str,
                     rules: ValidationConfig) -> ValidationOutcome:
    title = (title or "").strip()
    body = (body or "").strip()
    # Insufficient body text takes precedence over title issues.
    if rules.require_body and len(body) < rules.min_body_chars:
        return ValidationOutcome("extraction_failed", "EmptyBody" if not body else "LowBodyText", False)
    if rules.require_title and (not title or title.casefold() == publisher.casefold()):
        return ValidationOutcome("needs_review", "MissingOrGenericTitle", True)
    return ValidationOutcome("extracted", None, False)