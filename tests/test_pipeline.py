"""End-to-end runs against a fake publisher (httpx.MockTransport + SYNTHETIC pages)."""
import httpx
import pytest
from sqlmodel import Session, create_engine, func, select

from news_scraper.db.models import Article, ExtractionRun, SourceEndpoint
from news_scraper.db.session import init_db
from news_scraper.fetching.http_client import PoliteFetcher
from news_scraper.pipeline.health import compute_health
from news_scraper.pipeline.ingest import run_source
from news_scraper.settings import Settings, SourceConfig


def page(slug: str, topic: str, canonical: str | None = None) -> str:
    """SYNTHETIC article page with a unique body per topic (well over 300 characters)."""
    canonical = canonical or f"https://t.test/a/{slug}"
    paras = "".join(
        f"<p>{topic} paragraph {i}: officials explained the details of the {topic} plan to residents on Tuesday evening, "
        f"and several speakers raised questions about timing, funding and the effect on nearby neighbourhoods.</p>"
        for i in range(1, 5))
    return (f'<html><head><title>{topic.title()} plan approved | T News</title>'
            f'<link rel="canonical" href="{canonical}">'
            f'<meta name="author" content="Sam Writer">'
            f'<meta property="article:published_time" content="2026-12-10T08:00:00Z"></head>'
            f'<body><nav>Home | World</nav><article><h1>{topic.title()} plan approved</h1>{paras}</article>'
            f'<footer>Copyright T News</footer></body></html>')


FEED = """<?xml version="1.0"?><rss version="2.0"><channel><title>T</title><link>https://t.test</link><description>d</description>
<item><title>1</title><link>https://t.test/a/1</link></item>
<item><title>2</title><link>https://t.test/a/2</link></item>
<item><title>gone</title><link>https://t.test/a/gone</link></item>
<item><title>copy</title><link>https://t.test/a/copy</link></item>
</channel></rss>"""

PAGES = {
    "/a/1": page("1", "harbour"),
    "/a/2": page("2", "library"),
    "/a/copy": page("1", "harbour"),  # same content, other URL, same canonical -> duplicate
}


def build(tmp_path, handler):
    engine = create_engine(f"sqlite:///{tmp_path / 'p.db'}")
    init_db(engine)
    cfg = SourceConfig(
        id="t", name="T News", homepage_url="https://t.test", language="en",
        endpoints=[{"type": "rss", "url": "https://t.test/feed.xml"}],
        access={"min_delay_seconds": 0, "allowed_domains": ["t.test"]})

    def server(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return handler(request)

    fetcher = PoliteFetcher(Settings(), cfg.access, client=httpx.Client(transport=httpx.MockTransport(server)),
                            sleep=lambda s: None)
    return engine, cfg, fetcher


def healthy_handler(request):
    if request.url.path == "/feed.xml":
        return httpx.Response(200, content=FEED.encode())
    if request.url.path in PAGES:
        return httpx.Response(200, text=PAGES[request.url.path])
    return httpx.Response(404)


def test_run_then_repeat_creates_no_duplicates(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    first = run_source(engine, Settings(), cfg, fetcher=fetcher)
    assert (first.discovered, first.extracted, first.duplicates, first.fetch_failed) == (4, 2, 1, 1)

    second = run_source(engine, Settings(), cfg, fetcher=fetcher)
    assert (second.skipped_seen, second.extracted, second.fetch_failed) == (4, 0, 0)  # nothing refetched

    with Session(engine) as s:
        statuses = sorted(s.exec(select(Article.status)).all())
        assert statuses == ["duplicate", "extracted", "extracted", "failed"]  # 4 rows after 2 runs
        failed = s.exec(select(Article).where(Article.status == "failed")).one()
        assert failed.failure_reason == "Gone"  # permanent failure recorded with a reason
        dup = s.exec(select(Article).where(Article.status == "duplicate")).one()
        assert dup.failure_reason.startswith("duplicate_canonical_of_")


def test_stage_rows_are_logged_for_every_article(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    with Session(engine) as s:
        a = s.exec(select(Article).where(Article.source_url == "https://t.test/a/1")).one()
        stages = [r.stage for r in s.exec(select(ExtractionRun).where(ExtractionRun.article_id == a.id)
                                          .order_by(ExtractionRun.id)).all()]
        assert stages == ["fetch", "extract", "validate", "dedupe", "store"]
        gone = s.exec(select(ExtractionRun).where(ExtractionRun.error_class == "Gone")).one()
        assert (gone.stage, gone.status) == ("fetch", "failed")
        assert s.exec(select(func.count()).select_from(ExtractionRun)
                      .where(ExtractionRun.stage == "discovery", ExtractionRun.status == "success")).one() == 1


def test_transient_failure_is_retried_and_logged_but_not_stored_as_failed(tmp_path):
    calls = {"n": 0}

    def flaky(request):
        if request.url.path == "/a/1":
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(503)
        return healthy_handler(request)

    engine, cfg, fetcher = build(tmp_path, flaky)
    stats = run_source(engine, Settings(), cfg, fetcher=fetcher)
    assert stats.retries == 1 and stats.extracted == 2  # retry succeeded
    with Session(engine) as s:
        assert s.exec(select(func.count()).select_from(ExtractionRun).where(ExtractionRun.status == "retry")).one() == 1


def test_persistent_outage_is_not_stored_permanently_so_next_run_retries(tmp_path):
    def down(request):
        return httpx.Response(503) if request.url.path == "/a/2" else healthy_handler(request)

    engine, cfg, fetcher = build(tmp_path, down)
    first = run_source(engine, Settings(), cfg, fetcher=fetcher)
    assert first.fetch_failed == 2  # /a/2 (503) and /a/gone (404)
    with Session(engine) as s:
        assert s.exec(select(Article).where(Article.source_url == "https://t.test/a/2")).first() is None
    second = run_source(engine, Settings(), cfg, fetcher=fetcher)
    assert second.skipped_seen == 3  # /a/1, /a/copy, /a/gone are known; /a/2 is tried again
    assert second.fetch_failed == 1


def test_discovery_outage_is_recorded_and_flips_source_to_degraded(tmp_path):
    engine, cfg, fetcher = build(tmp_path, lambda request: httpx.Response(503))
    for _ in range(3):
        stats = run_source(engine, Settings(), cfg, fetcher=fetcher)
        assert stats.discovery_failed == 1 and stats.discovered == 0
    with Session(engine) as s:
        assert s.exec(select(SourceEndpoint.consecutive_failures)).one() == 3
        health = compute_health(s, "t")
    assert health.status == "degraded" and "3 consecutive failed discovery runs" in health.reasons[0]


def test_recovery_resets_the_failure_counter(tmp_path):
    state = {"up": False}

    def toggling(request):
        return healthy_handler(request) if state["up"] else httpx.Response(503)

    engine, cfg, fetcher = build(tmp_path, toggling)
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    state["up"] = True
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    with Session(engine) as s:
        assert s.exec(select(SourceEndpoint.consecutive_failures)).one() == 0
        assert compute_health(s, "t").status == "ok"


def test_non_feed_response_counts_as_discovery_failure(tmp_path):
    engine, cfg, fetcher = build(tmp_path, lambda r: httpx.Response(200, text="<html>Maintenance</html>"))
    stats = run_source(engine, Settings(), cfg, fetcher=fetcher)
    assert stats.discovery_failed == 1
    with Session(engine) as s:
        assert s.exec(select(ExtractionRun.error_class).where(ExtractionRun.stage == "discovery")).one() == "ParseError"


def test_sitemap_endpoint_discovers_urls(tmp_path):
    sitemap = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               '<url><loc>https://t.test/a/1</loc><lastmod>2026-12-10</lastmod></url>'
               '<url><loc>https://t.test/a/2</loc><lastmod>2026-12-09</lastmod></url></urlset>')

    def handler(request):
        if request.url.path == "/news.xml":
            return httpx.Response(200, content=sitemap.encode())
        return healthy_handler(request)

    engine, cfg, fetcher = build(tmp_path, handler)
    cfg.endpoints[0].type, cfg.endpoints[0].url = "sitemap", "https://t.test/news.xml"
    stats = run_source(engine, Settings(), cfg, fetcher=fetcher)
    assert (stats.discovered, stats.extracted) == (2, 2)
    with Session(engine) as s:
        assert set(s.exec(select(Article.discovered_via)).all()) == {"sitemap"}


def test_same_article_in_feed_and_sitemap_is_fetched_once(tmp_path):
    sitemap = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               '<url><loc>https://t.test/a/1?utm_source=sm</loc></url></urlset>')
    hits = {"/a/1": 0}

    def handler(request):
        if request.url.path == "/news.xml":
            return httpx.Response(200, content=sitemap.encode())
        if request.url.path in hits:
            hits[request.url.path] += 1
        return healthy_handler(request)

    engine, cfg, fetcher = build(tmp_path, handler)
    cfg.endpoints.append(type(cfg.endpoints[0])(type="sitemap", url="https://t.test/news.xml"))
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    assert hits["/a/1"] == 1
