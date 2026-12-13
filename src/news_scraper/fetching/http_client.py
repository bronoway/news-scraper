"""Rate-limited HTTP fetching with robots.txt checks and transient retries."""
from __future__ import annotations

import logging
import time
from typing import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from news_scraper.settings import AccessConfig, Settings

log = logging.getLogger(__name__)

MAX_REDIRECTS = 5


class FetchError(Exception):
    """Classify fetch failures for the ingestion pipeline.

    Permanent failures are stored and skipped by automatic collection.
    Retryable failures can be retried in the current run.
    Other failures are deferred until the next run.
    """

    def __init__(self, message: str, *, error_class: str, status_code: int | None = None,
                 permanent: bool = False, retryable: bool = False, retry_after: float | None = None):
        super().__init__(message)
        self.error_class = error_class
        self.status_code = status_code
        self.permanent = permanent
        self.retryable = retryable
        self.retry_after = retry_after
        self.attempts = 1


def _parse_retry_after(value: str | None) -> float | None:
    """Parse Retry-After seconds; use normal backoff for HTTP dates."""
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


class PoliteFetcher:
    def __init__(self, settings: Settings, access: AccessConfig, client: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self._access = access
        self._settings = settings
        self._ua_name = settings.user_agent_name
        self._sleep = sleep  # injectable so tests don't really wait
        self._clock = clock
        self._client = client or httpx.Client(
            headers={"User-Agent": settings.user_agent},
            timeout=httpx.Timeout(connect=settings.connect_timeout, read=settings.read_timeout, write=10.0, pool=10.0),
            follow_redirects=False,  # Check each article redirect against domain and robots.txt restrictions.
        )
        self._allowed = {d.lower() for d in access.allowed_domains}
        self._last_request: float | None = None
        self._robots: dict[str, RobotFileParser] = {}
        self._retry_errors: list[str] = []

    def __enter__(self) -> "PoliteFetcher":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def drain_retries(self) -> list[str]:
        """Return and clear recorded retry error classes."""
        retries, self._retry_errors = self._retry_errors, []
        return retries

    def _delay_for(self, origin: str) -> float:
        """Use the longer of the configured delay and robots.txt Crawl-delay."""
        rp = self._robots.get(origin)
        crawl = rp.crawl_delay(self._ua_name) if rp else None
        return max(self._access.min_delay_seconds, float(crawl or 0))

    def _wait(self, origin: str) -> None:
        if self._last_request is None:
            return
        remaining = self._delay_for(origin) - (self._clock() - self._last_request)
        if remaining > 0:
            self._sleep(remaining)

    def _robots_for(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        rp = RobotFileParser()
        try:
            self._wait(origin)
            resp = self._client.get(f"{origin}/robots.txt", follow_redirects=True)  # http->https / www redirects
            self._last_request = self._clock()
            if resp.status_code < 400:
                rp.parse(resp.text.splitlines())
            elif resp.status_code < 500:
                rp.parse([])  # Treat 4xx as unavailable robots.txt rules.
            else:
                rp.disallow_all = True  # Disallow crawling when robots.txt returns a server error.
        except httpx.HTTPError:
            rp.disallow_all = True
        rp.modified()  # without this, can_fetch() returns False for parsed files
        self._robots[origin] = rp
        return rp

    def _check_allowed(self, url: str) -> str:
        """Check domain and robots.txt restrictions; return the origin."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host not in self._allowed:
            raise FetchError(f"{host} not in allowed_domains", error_class="DomainNotAllowed", permanent=True)
        origin = f"{parts.scheme}://{parts.netloc}"
        if self._access.respect_robots:
            rp = self._robots_for(url)
            if not rp.can_fetch(self._ua_name, url):
                raise FetchError("Blocked by robots.txt", error_class="RobotsDisallowed", permanent=True)
            delay = self._delay_for(origin)
            if delay > self._access.max_delay_seconds:
                raise FetchError(
                    f"robots.txt asks for {delay:.0f}s between requests; max_delay_seconds is {self._access.max_delay_seconds:.0f}s",
                    error_class="CrawlDelayTooLong")
        return origin

    def _check_status(self, resp: httpx.Response) -> httpx.Response:
        code = resp.status_code
        if code < 400:
            return resp
        retry_after = _parse_retry_after(resp.headers.get("retry-after"))
        if code in (404, 410):
            raise FetchError(f"HTTP {code}", error_class="Gone", status_code=code, permanent=True)
        if code in (401, 403):  # Do not retry access denials.
            raise FetchError(f"HTTP {code}", error_class="AccessDenied", status_code=code, permanent=True)
        if code in (408, 429) or code >= 500:
            raise FetchError(f"HTTP {code}", error_class=f"HTTP{code}", status_code=code,
                             retryable=True, retry_after=retry_after)
        raise FetchError(f"HTTP {code}", error_class=f"HTTP{code}", status_code=code, permanent=True)

    def _attempt(self, url: str) -> httpx.Response:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            origin = self._check_allowed(current)
            self._wait(origin)
            try:
                resp = self._client.get(current)
            except httpx.TimeoutException as exc:
                raise FetchError(str(exc) or "timeout", error_class="Timeout", retryable=True) from exc
            except httpx.HTTPError as exc:
                raise FetchError(str(exc) or type(exc).__name__, error_class=type(exc).__name__, retryable=True) from exc
            finally:
                self._last_request = self._clock()
            if resp.is_redirect:
                current = str(resp.url.join(resp.headers["location"]))
                continue
            return self._check_status(resp)
        raise FetchError("Too many redirects", error_class="TooManyRedirects", permanent=True)

    def get(self, url: str) -> httpx.Response:
        for attempt in range(self._settings.max_retries + 1):
            try:
                return self._attempt(url)
            except FetchError as exc:
                exc.attempts = attempt + 1
                too_late = exc.retry_after is not None and exc.retry_after > self._settings.max_retry_after_seconds
                if not exc.retryable or attempt == self._settings.max_retries or too_late:
                    raise
                self._retry_errors.append(exc.error_class)
                pause = self._settings.backoff_base_seconds * (2 ** attempt)
                if exc.retry_after is not None:
                    pause = max(pause, exc.retry_after)
                log.info("fetch_retry", extra={"url": url, "stage": "fetch", "error_class": exc.error_class,
                                               "attempt": attempt + 1, "detail": f"waiting {pause:.1f}s"})
                self._sleep(pause)
        raise AssertionError("unreachable")
