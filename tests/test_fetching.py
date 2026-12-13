"""Fetcher behaviour against a fake HTTP server (httpx.MockTransport). Nothing here touches the network."""
import httpx
import pytest

from news_scraper.fetching.http_client import FetchError, PoliteFetcher
from news_scraper.settings import AccessConfig, Settings

ROBOTS_OK = "User-agent: *\nAllow: /\n"


def make_fetcher(handler, robots=ROBOTS_OK, min_delay=0.0, **access_kw):
    sleeps: list[float] = []

    def server(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(server))
    access = AccessConfig(min_delay_seconds=min_delay, allowed_domains=["t.test"], **access_kw)
    return PoliteFetcher(Settings(), access, client=client, sleep=sleeps.append), sleeps


def counting(*responses):
    """Handler that returns the given responses in order (the last one repeats) and counts calls."""
    calls = []

    def handler(request):
        calls.append(request.url)
        r = responses[min(len(calls), len(responses)) - 1]
        if isinstance(r, Exception):
            raise r
        return r

    return handler, calls


def test_429_is_retried_then_succeeds():
    handler, calls = counting(httpx.Response(429), httpx.Response(200, text="ok"))
    fetcher, sleeps = make_fetcher(handler)
    assert fetcher.get("https://t.test/a").text == "ok"
    assert len(calls) == 2 and sleeps == [2.0]
    assert fetcher.drain_retries() == ["HTTP429"] and fetcher.drain_retries() == []


def test_server_outage_gives_up_after_two_retries_with_exponential_backoff():
    handler, calls = counting(httpx.Response(503))
    fetcher, sleeps = make_fetcher(handler)
    with pytest.raises(FetchError) as err:
        fetcher.get("https://t.test/a")
    assert len(calls) == 3 and sleeps == [2.0, 4.0]
    assert (err.value.error_class, err.value.attempts, err.value.permanent) == ("HTTP503", 3, False)


@pytest.mark.parametrize("code", [404, 410])
def test_gone_is_not_retried_and_is_permanent(code):
    handler, calls = counting(httpx.Response(code))
    fetcher, sleeps = make_fetcher(handler)
    with pytest.raises(FetchError) as err:
        fetcher.get("https://t.test/a")
    assert len(calls) == 1 and sleeps == []
    assert err.value.error_class == "Gone" and err.value.permanent


def test_forbidden_is_permanent_and_not_retried():
    handler, calls = counting(httpx.Response(403))
    fetcher, _ = make_fetcher(handler)
    with pytest.raises(FetchError) as err:
        fetcher.get("https://t.test/a")
    assert len(calls) == 1 and err.value.error_class == "AccessDenied" and err.value.permanent


def test_timeout_is_retried_then_fails():
    handler, calls = counting(httpx.ReadTimeout("slow"))
    fetcher, _ = make_fetcher(handler)
    with pytest.raises(FetchError) as err:
        fetcher.get("https://t.test/a")
    assert len(calls) == 3 and err.value.error_class == "Timeout" and not err.value.permanent


def test_retry_after_is_respected_but_not_if_absurdly_long():
    handler, _ = counting(httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, text="ok"))
    fetcher, sleeps = make_fetcher(handler)
    fetcher.get("https://t.test/a")
    assert sleeps == [7.0]

    handler, calls = counting(httpx.Response(429, headers={"Retry-After": "3600"}))
    fetcher, sleeps = make_fetcher(handler)
    with pytest.raises(FetchError):
        fetcher.get("https://t.test/a")
    assert len(calls) == 1 and sleeps == []  # gave up for this run instead of waiting an hour


def test_redirect_off_domain_is_blocked_before_following():
    handler, calls = counting(httpx.Response(301, headers={"Location": "https://evil.test/x"}))
    fetcher, _ = make_fetcher(handler)
    with pytest.raises(FetchError) as err:
        fetcher.get("https://t.test/a")
    assert err.value.error_class == "DomainNotAllowed" and len(calls) == 1


def test_redirect_on_domain_is_followed():
    handler, calls = counting(httpx.Response(301, headers={"Location": "/b"}), httpx.Response(200, text="b"))
    fetcher, _ = make_fetcher(handler)
    resp = fetcher.get("https://t.test/a")
    assert resp.text == "b" and str(resp.url) == "https://t.test/b"


def test_robots_disallow():
    handler, calls = counting(httpx.Response(200))
    fetcher, _ = make_fetcher(handler, robots="User-agent: *\nDisallow: /private\n")
    with pytest.raises(FetchError) as err:
        fetcher.get("https://t.test/private/x")
    assert err.value.error_class == "RobotsDisallowed" and err.value.permanent and calls == []


def test_huge_crawl_delay_refuses_the_source_instead_of_sleeping():
    handler, calls = counting(httpx.Response(200))
    fetcher, sleeps = make_fetcher(handler, robots="User-agent: *\nCrawl-delay: 3600\n")
    with pytest.raises(FetchError) as err:
        fetcher.get("https://t.test/a")
    assert err.value.error_class == "CrawlDelayTooLong" and not err.value.permanent and calls == []


def test_small_crawl_delay_is_honoured():
    handler, _ = counting(httpx.Response(200, text="ok"))
    fetcher, sleeps = make_fetcher(handler, robots="User-agent: *\nCrawl-delay: 10\n", min_delay=1.0)
    fetcher.get("https://t.test/a")
    assert sleeps and 9 < sleeps[-1] <= 10  # waited for the robots delay, not just our 1s


def test_min_delay_between_requests():
    handler, _ = counting(httpx.Response(200, text="ok"))
    fetcher, sleeps = make_fetcher(handler, min_delay=3.0)
    fetcher.get("https://t.test/a")
    fetcher.get("https://t.test/b")
    assert sleeps and all(2.5 < s <= 3.0 for s in sleeps)


def test_domain_not_allowed():
    handler, calls = counting(httpx.Response(200))
    fetcher, _ = make_fetcher(handler)
    with pytest.raises(FetchError) as err:
        fetcher.get("https://other.test/a")
    assert err.value.error_class == "DomainNotAllowed" and calls == []
