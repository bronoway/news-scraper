import httpx
import pytest
from sqlmodel import Session, func, select

from news_scraper.db.models import Article, ArticleRawHtml, ExtractionRun
from news_scraper.pipeline.ingest import run_source
from news_scraper.pipeline.retry import retry_article
from news_scraper.settings import Settings
from test_pipeline import PAGES, build, healthy_handler  # fake publisher helpers (SYNTHETIC pages)


def make_state_handler():
    """/a/1 answers 404 until state['fixed'] is set, then serves its page; /a/2 can be made to 503."""
    state = {"a1": 404, "a2": 200}

    def handler(request):
        if request.url.path == "/feed.xml":
            return httpx.Response(200, content=b'<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>'
                                  b'<link>https://t.test</link><description>d</description>'
                                  b'<item><title>1</title><link>https://t.test/a/1</link></item>'
                                  b'<item><title>2</title><link>https://t.test/a/2</link></item></channel></rss>')
        if request.url.path == "/a/1":
            return httpx.Response(state["a1"], text=PAGES["/a/1"]) if state["a1"] == 200 else httpx.Response(state["a1"])
        if request.url.path == "/a/2":
            return httpx.Response(state["a2"], text=PAGES["/a/2"]) if state["a2"] == 200 else httpx.Response(state["a2"])
        return httpx.Response(404)

    return handler, state


def article_id(engine, path):
    with Session(engine) as s:
        return s.exec(select(Article.id).where(Article.source_url == f"https://t.test{path}")).one()


def test_retry_of_a_permanent_failure_that_now_works(tmp_path):
    handler, state = make_state_handler()
    engine, cfg, fetcher = build(tmp_path, handler)
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    old_id = article_id(engine, "/a/1")
    with Session(engine) as s:
        assert s.get(Article, old_id).status == "failed"

    state["a1"] = 200  # the publisher fixed the page
    result = retry_article(engine, Settings(), cfg, old_id, fetcher=fetcher)

    assert result["retried"] and result["previous_status"] == "failed" and result["status"] == "extracted"
    with Session(engine) as s:
        rows = s.exec(select(Article).where(Article.source_url == "https://t.test/a/1")).all()
        assert len(rows) == 1 and rows[0].status == "extracted" and rows[0].id == result["article_id"]
        assert s.get(Article, old_id) is None  # old record replaced
        assert s.get(ArticleRawHtml, old_id) is None
        assert s.exec(select(func.count()).select_from(ArticleRawHtml)).one() == 2  # the new one + /a/2
        # history survives, just unlinked from the deleted article
        gone = s.exec(select(ExtractionRun).where(ExtractionRun.error_class == "Gone")).one()
        assert gone.article_id is None


def test_retry_that_hits_a_transient_error_keeps_the_original_untouched(tmp_path):
    handler, state = make_state_handler()
    engine, cfg, fetcher = build(tmp_path, handler)
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    old_id = article_id(engine, "/a/1")
    with Session(engine) as s:
        original_hash = s.get(Article, old_id).url_hash

    state["a1"] = 503  # publisher is down during the retry
    result = retry_article(engine, Settings(), cfg, old_id, fetcher=fetcher)

    assert result["retried"] is False and result["status"] == "failed" and result["article_id"] == old_id
    with Session(engine) as s:
        a = s.get(Article, old_id)
        assert a.url_hash == original_hash and a.failure_reason == "Gone"  # exactly as before
        assert s.exec(select(func.count()).select_from(Article)).one() == 2

    # and a later successful retry still works
    state["a1"] = 200
    assert retry_article(engine, Settings(), cfg, old_id, fetcher=fetcher)["status"] == "extracted"


def test_extracted_articles_cannot_be_retried(tmp_path):
    handler, state = make_state_handler()
    engine, cfg, fetcher = build(tmp_path, handler)
    run_source(engine, Settings(), cfg, fetcher=fetcher)
    with pytest.raises(ValueError, match="extracted"):
        retry_article(engine, Settings(), cfg, article_id(engine, "/a/2"), fetcher=fetcher)


def test_unknown_article(tmp_path):
    engine, cfg, fetcher = build(tmp_path, healthy_handler)
    with pytest.raises(LookupError):
        retry_article(engine, Settings(), cfg, 999, fetcher=fetcher)
