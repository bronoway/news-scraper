"""Runtime settings and source configuration models."""
from __future__ import annotations

import os
from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field


class Settings(BaseModel):
    database_url: str = "sqlite:///data/news.db"
    sources_file: Path = Path("config/sources.yaml")
    user_agent_name: str = "NewsScraperMVP"
    contact_url: str = "https://example.com/contact"  # Override NEWS_CONTACT_URL with a real crawler contact.
    connect_timeout: float = 10.0
    read_timeout: float = 30.0
    max_retries: int = 2  # Retries after the initial attempt.
    backoff_base_seconds: float = 2.0
    max_retry_after_seconds: float = 60.0  # Defer requests with a longer Retry-After.
    # Tune scheduler defaults against observed collection times.
    scheduler_run_limit: int = 25  # Maximum new article fetches per run.
    scheduler_jitter_seconds: int = 60  # Spread scheduled requests across publishers.
    log_level: str = "INFO"
    auth_origin: str = ""
    auth_cookie_secure: bool = True
    auth_session_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    environment: Literal["development", "production"] = "development"
    embedded_scheduler: bool = False
    trusted_proxy_ips: str = ""
    enable_api_docs: bool | None = None

    @property
    def api_docs_enabled(self) -> bool:
        if self.enable_api_docs is not None:
            return self.enable_api_docs
        return self.environment == "development"

    @property
    def proxy_ips(self) -> str:
        addresses = [value.strip() for value in self.trusted_proxy_ips.split(",") if value.strip()]
        for address in addresses:
            ip_address(address)  # Reject wildcards, names and broad networks.
        return ",".join(addresses)

    def validate_deployment(self) -> None:
        self.proxy_ips
        if self.environment != "production":
            return
        if not self.auth_cookie_secure or not self.auth_origin.startswith("https://"):
            raise ValueError("Production requires an HTTPS origin and secure cookies")
        if not self.embedded_scheduler:
            raise ValueError("Production requires the embedded scheduler")
        if not self.proxy_ips:
            raise ValueError("Production requires an explicitly trusted proxy IP")
        contact = urlsplit(self.contact_url)
        if (contact.scheme not in ("http", "https") or not contact.hostname
                or contact.hostname == "example.com"):
            raise ValueError("Production requires a crawler contact URL")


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


class EndpointConfig(BaseModel):
    type: str  # rss | sitemap | api | category
    url: str
    schedule: str = "0 * * * *"


class AccessConfig(BaseModel):
    respect_robots: bool = True
    min_delay_seconds: float = 5.0
    # Skip sources that require a longer crawl delay.
    max_delay_seconds: float = 120.0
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
    source_config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {s["id"]: SourceConfig(**s) for s in source_config.get("sources", [])}
