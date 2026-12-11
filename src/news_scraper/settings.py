"""Runtime settings (env vars) and the Pydantic models for sources.yaml."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class Settings(BaseModel):
    database_url: str = "sqlite:///data/news.db"
    sources_file: Path = Path("config/sources.yaml")
    user_agent_name: str = "NewsScraperMVP"
    contact_url: str = "https://example.com/contact"  # TODO: set NEWS_CONTACT_URL to a real contact
    connect_timeout: float = 10.0
    read_timeout: float = 30.0
    log_level: str = "INFO"

    @property
    def user_agent(self) -> str:
        return f"{self.user_agent_name}/0.1 (+{self.contact_url})"


@lru_cache
def get_settings() -> Settings:
    # Any field can be overridden with NEWS_<FIELD>, e.g. NEWS_CONTACT_URL.
    overrides = {
        name: os.environ[f"NEWS_{name.upper()}"]
        for name in Settings.model_fields
        if f"NEWS_{name.upper()}" in os.environ
    }
    return Settings(**overrides)


# ---- sources.yaml models ----
class EndpointConfig(BaseModel):
    type: str  # rss | sitemap | api | category
    url: str
    schedule: str = "0 * * * *"


class AccessConfig(BaseModel):
    respect_robots: bool = True
    min_delay_seconds: float = 5.0
    max_concurrency: int = 1
    allowed_domains: list[str]


class ExtractionConfig(BaseModel):
    primary: str = "trafilatura"


class ValidationConfig(BaseModel):
    min_body_chars: int = 300
    require_title: bool = True
    require_body: bool = True


class SourceConfig(BaseModel):
    id: str
    name: str
    homepage_url: str
    language: str
    country: str | None = None
    enabled: bool = True
    endpoints: list[EndpointConfig]
    access: AccessConfig
    extraction: ExtractionConfig = Field(default_factory=ExtractionConfig)
    validation: ValidationConfig = Field(default_factory=ValidationConfig)


def load_sources(path: Path) -> dict[str, SourceConfig]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {s["id"]: SourceConfig(**s) for s in data.get("sources", [])}