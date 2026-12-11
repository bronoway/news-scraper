"""Polite HTTP: allowed domains, robots.txt, per-source delay, timeouts. (Retries arrive in Milestone 2.)"""
from __future__ import annotations

import logging
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from news_scraper.settings import AccessConfig, Settings

log = logging.getLogger(__name__)


class FetchError(Exception):
    def __init__(self, message: str, *, error_class: str, status_code: int | None = None, permanent: bool = False):
        super().__init__(message)
        self.error_class = error_class
        self.status_code = status_code
        self.permanent = permanent  # True = don't retry (404/410, robots, bad domain)


class PoliteFetcher:
    def __init__(self, settings: Settings, access: AccessConfig, client: httpx.Client | None = None):
        self._access = access
        self._ua_name = settings.user_agent_name
        self._client = client or httpx.Client(
            headers={"User-Agent": settings.user_agent},
            timeout=httpx.Timeout(connect=settings.connect_timeout, read=settings.read_timeout, write=10.0, pool=10.0),
            follow_redirects=True,
        )
        self._allowed = {d.lower() for d in access.allowed_domains}
        self._last_request: float | None = None
        self._robots: dict[str, RobotFileParser] = {}

    def __enter__(self) -> "PoliteFetcher":
        return self

    def __exit__(self, *exc) -> None:
        self._client.close()

    def _wait(self) -> None:
        if self._last_request is None:
            return
        remaining = self._access.min_delay_seconds - (time.monotonic() - self._last_request)
        if remaining > 0:
            time.sleep(remaining)

    def _robots_for(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        rp = RobotFileParser()
        try:
            self._wait()
            resp = self._client.get(f"{origin}/robots.txt")
            self._last_request = time.monotonic()
            if resp.status_code < 400:
                rp.parse(resp.text.splitlines())
            elif resp.status_code < 500:
                rp.parse([])  # 4xx = no rules published -> allow
            else:
                rp.disallow_all = True  # 5xx = be conservative
        except httpx.HTTPError:
            rp.disallow_all = True
        rp.modified()  # without this, can_fetch() returns False for parsed files
        self._robots[origin] = rp
        return rp

    def get(self, url: str) -> httpx.Response:
        host = (urlsplit(url).hostname or "").lower()
        if host not in self._allowed:
            raise FetchError(f"{host} not in allowed_domains", error_class="DomainNotAllowed", permanent=True)
        if self._access.respect_robots and not self._robots_for(url).can_fetch(self._ua_name, url):
            raise FetchError("Blocked by robots.txt", error_class="RobotsDisallowed", permanent=True)
        self._wait()
        try:
            resp = self._client.get(url)
        except httpx.TimeoutException as exc:
            raise FetchError(str(exc), error_class="Timeout") from exc
        except httpx.HTTPError as exc:
            raise FetchError(str(exc), error_class=type(exc).__name__) from exc
        finally:
            self._last_request = time.monotonic()
        if resp.status_code in (404, 410):
            raise FetchError(f"HTTP {resp.status_code}", error_class="Gone", status_code=resp.status_code, permanent=True)
        if resp.status_code >= 400:
            raise FetchError(f"HTTP {resp.status_code}", error_class=f"HTTP{resp.status_code}", status_code=resp.status_code)
        return resp