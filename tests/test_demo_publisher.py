"""Exercise the actual HTTP demo publisher and collection pipeline."""

import runpy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Thread

import httpx
import pytest
from sqlmodel import Session, select

from news_scraper.db.models import Article
from news_scraper.db.session import get_initialized_engine
from news_scraper.discovery.rss import parse_feed
from news_scraper.fetching.http_client import PoliteFetcher
from news_scraper.pipeline.ingest import run_source
from news_scraper.settings import Settings, load_sources


ROOT = Path(__file__).resolve().parents[1]
create_server = runpy.run_path(str(ROOT / "scripts/demo_publisher.py"))["create_server"]


@pytest.fixture
def publisher():
    now = [datetime(2026, 12, 13, 12, 30, tzinfo=timezone.utc)]
    with create_server(port=0, clock=lambda: now[0]) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", now
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_demo_config_is_isolated_and_respects_crawl_rules():
    demo_env = dict(line.split("=", 1) for line in (ROOT / ".env.demo.example").read_text().splitlines()
                    if line and not line.startswith("#"))
    assert demo_env["NEWS_DATABASE_URL"] == "sqlite:///data/demo.db"
    assert demo_env["NEWS_EMBEDDED_SCHEDULER"] == "false"
    sources = load_sources(ROOT / demo_env["NEWS_SOURCES_FILE"])
    assert set(sources) == {"demo-wire", "tech-bulletin", "green-journal"}
    cfg = sources["demo-wire"]
    assert cfg.enabled and cfg.access.allowed_domains == ["127.0.0.1"]
    assert cfg.access.respect_robots and cfg.access.min_delay_seconds == 5 and cfg.access.max_concurrency == 1
    assert cfg.endpoints[0].url == "http://127.0.0.1:8765/feed.xml"
    assert cfg.endpoints[0].schedule == "0 * * * *"
    for slug, minute in (("tech-bulletin", 20), ("green-journal", 40)):
        channel = sources[slug]
        assert channel.enabled and channel.access.allowed_domains == ["127.0.0.1"]
        assert channel.access.respect_robots and channel.access.min_delay_seconds == 5
        assert channel.access.max_concurrency == 1
        assert channel.endpoints[0].url == f"http://127.0.0.1:8765/{slug}/feed.xml"
        assert channel.endpoints[0].schedule == f"{minute} * * * *"
    assert not load_sources(ROOT / "config/sources.yaml")["guardian-world"].enabled


def test_rss_editions_are_stable_and_advance_hourly(publisher):
    origin, now = publisher
    with httpx.Client(trust_env=False) as client:
        assert "Crawl-delay: 5" in client.get(origin + "/robots.txt").text
        first = parse_feed(client.get(origin + "/feed.xml").content)
        assert len(first) == 5 and len({a.url for a in first}) == 5
        assert all(a.title.startswith("Synthetic:") and a.url.startswith(origin) for a in first)
        assert first[-1].published_at == now[0].replace(minute=0)
        assert first == parse_feed(client.get(origin + "/feed.xml").content)
        old_url = first[0].url
        old_page = client.get(old_url).text
        assert "not real reporting" in old_page and old_url in old_page
        assert 'property="og:image"' in old_page
        for name in ("ferry.svg", "library.svg", "garden.svg", "workshop.svg", "transport-app.svg"):
            image = client.get(origin + "/images/demo/" + name)
            assert image.status_code == 200 and image.headers["content-type"] == "image/svg+xml"
        assert client.get(origin + "/images/demo/unknown.svg").status_code == 404
        assert client.get(origin + "/articles/not-an-hour").status_code == 404
        assert client.get(origin + "/articles/99999999").status_code == 404
        assert client.get(origin + "/.env").status_code == 404
        now[0] += timedelta(hours=1)
        next_feed = parse_feed(client.get(origin + "/feed.xml").content)
        assert next_feed[:-1] == first[1:]
        assert next_feed[-1].url != first[-1].url
        assert client.get(old_url).text == old_page


def test_real_collection_skips_repeats_and_ingests_new_edition(tmp_path, publisher):
    origin, now = publisher
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'demo.db'}")
    cfg = load_sources(ROOT / "config/sources.demo.yaml")["demo-wire"]
    cfg.homepage_url = origin
    cfg.endpoints[0].url = origin + "/feed.xml"
    settings = Settings()
    try:
        # Real loopback requests; skip wall-clock waiting only in this test.
        with PoliteFetcher(settings, cfg.access, client=httpx.Client(trust_env=False),
                           sleep=lambda _: None) as fetcher:
            first = run_source(engine, settings, cfg, fetcher=fetcher)
            assert (first.discovered, first.extracted, first.duplicates, first.unhandled_errors) == (5, 5, 0, 0)
            repeat = run_source(engine, settings, cfg, fetcher=fetcher)
            assert (repeat.skipped_seen, repeat.extracted, repeat.duplicates) == (5, 0, 0)
            now[0] += timedelta(hours=1)
            later = run_source(engine, settings, cfg, fetcher=fetcher)
            assert (later.skipped_seen, later.extracted, later.duplicates) == (4, 1, 0)
        with Session(engine) as session:
            articles = session.exec(select(Article)).all()
            assert len(articles) == 6
            assert len({a.content_hash for a in articles}) == 6
            assert all(a.status == "extracted" and a.title.startswith("Synthetic:") for a in articles)
            assert all(a.body_char_count >= 300 and a.published_at for a in articles)
            assert all(a.lead_image_url and a.lead_image_url.startswith(origin + "/images/demo/")
                       for a in articles)
    finally:
        engine.dispose()


def test_multiple_publishers_collect_independently(tmp_path, publisher):
    origin, now = publisher
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'multi.db'}")
    configs = load_sources(ROOT / "config/sources.demo.yaml")
    settings = Settings()
    try:
        all_urls = set()
        with httpx.Client(trust_env=False) as client:
            for slug, cfg in configs.items():
                cfg.homepage_url = cfg.homepage_url.replace("http://127.0.0.1:8765", origin)
                endpoint = cfg.endpoints[0]
                endpoint.url = endpoint.url.replace("http://127.0.0.1:8765", origin)
                items = parse_feed(client.get(endpoint.url).content)
                assert len(items) == 5
                assert not all_urls.intersection(item.url for item in items)
                all_urls.update(item.url for item in items)
                assert items == parse_feed(client.get(endpoint.url).content)
                with PoliteFetcher(settings, cfg.access, client=httpx.Client(trust_env=False),
                                   sleep=lambda _: None) as fetcher:
                    first = run_source(engine, settings, cfg, fetcher=fetcher)
                    assert (first.extracted, first.duplicates, first.unhandled_errors) == (5, 0, 0)
                    repeat = run_source(engine, settings, cfg, fetcher=fetcher)
                    assert (repeat.skipped_seen, repeat.extracted) == (5, 0)
                    assert all("Synthetic:" in item.title for item in items)
            now[0] += timedelta(hours=1)
            for cfg in configs.values():
                with PoliteFetcher(settings, cfg.access, client=httpx.Client(trust_env=False),
                                   sleep=lambda _: None) as fetcher:
                    later = run_source(engine, settings, cfg, fetcher=fetcher)
                    assert (later.skipped_seen, later.extracted, later.duplicates) == (4, 1, 0)
        with Session(engine) as session:
            articles = session.exec(select(Article)).all()
            assert len(articles) == 18
            assert len({a.content_hash for a in articles}) == 18
            assert len({a.source_id for a in articles}) == 3
            assert all(a.lead_image_url and a.lead_image_url.startswith(origin + "/images/demo/")
                       for a in articles)
    finally:
        engine.dispose()
