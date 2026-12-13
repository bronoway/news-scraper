"""SQLModel database tables."""
from datetime import datetime, timezone

from sqlalchemy import Column, LargeBinary, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Source(SQLModel, table=True):
    __tablename__ = "sources"
    id: int | None = Field(default=None, primary_key=True)
    slug: str = Field(index=True, unique=True)  # the `id` from sources.yaml
    name: str
    homepage_url: str
    language: str
    country: str | None = None
    is_active: bool = True
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class SourceEndpoint(SQLModel, table=True):
    __tablename__ = "source_endpoints"
    __table_args__ = (UniqueConstraint("source_id", "endpoint_type", "url"),)
    id: int | None = Field(default=None, primary_key=True)
    source_id: int = Field(foreign_key="sources.id")
    endpoint_type: str
    url: str
    schedule_cron: str
    is_active: bool = True
    last_success_at: datetime | None = None
    last_attempt_at: datetime | None = None
    consecutive_failures: int = 0


class Article(SQLModel, table=True):
    __tablename__ = "articles"
    __table_args__ = (UniqueConstraint("source_id", "url_hash"),)
    id: int | None = Field(default=None, primary_key=True)
    source_id: int = Field(foreign_key="sources.id", index=True)
    source_url: str
    canonical_url: str | None = Field(default=None, index=True)
    url_hash: str = Field(index=True)
    publisher: str
    title: str | None = None
    body_text: str | None = None
    body_char_count: int | None = None
    authors_json: str = "[]"
    published_at: datetime | None = Field(default=None, index=True)
    published_at_missing: bool = False
    canonical_missing: bool = False
    language: str | None = None
    lead_image_url: str | None = None
    content_hash: str | None = Field(default=None, index=True)
    discovered_via: str
    discovered_at: datetime = Field(default_factory=utcnow)
    retrieved_at: datetime | None = None
    extraction_method: str | None = None
    extraction_confidence: float | None = None
    status: str = Field(index=True)  # extracted | needs_review | extraction_failed | duplicate | failed
    failure_reason: str | None = None
    needs_review: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class ArticleRawHtml(SQLModel, table=True):
    __tablename__ = "article_raw_html"
    article_id: int = Field(foreign_key="articles.id", primary_key=True)
    html_sha256: str
    html_gzip: bytes | None = Field(default=None, sa_column=Column(LargeBinary))
    stored_at: datetime = Field(default_factory=utcnow)


class ExtractionRun(SQLModel, table=True):
    """Pipeline stage event; discovery and transient fetch failures may have no article row."""
    __tablename__ = "extraction_runs"
    id: int | None = Field(default=None, primary_key=True)
    run_id: str = Field(index=True)
    source_id: int = Field(foreign_key="sources.id", index=True)
    article_id: int | None = Field(default=None, foreign_key="articles.id", index=True)
    url: str | None = None
    stage: str  # discovery | fetch | extract | validate | dedupe | store
    status: str  # success | retry | failed | skipped
    error_class: str | None = None
    error_message: str | None = None
    duration_ms: int | None = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


class User(SQLModel, table=True):
    __tablename__ = "users"
    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True)
    password_hash: str
    role: str
    is_active: bool = True
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AuthSession(SQLModel, table=True):
    __tablename__ = "auth_sessions"
    token_hash: str = Field(primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    created_at: int
    expires_at: int = Field(index=True)
