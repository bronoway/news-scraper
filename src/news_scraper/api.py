"""Authenticated inspection API and monitoring dashboard."""
from __future__ import annotations

import json
import threading
from typing import Callable

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from news_scraper.auth import Auth, COOKIE_NAME, LoginRequest, session_cookie
from news_scraper.dashboard import DASHBOARD_HTML, LOGIN_HTML
from news_scraper.db.models import Article, ExtractionRun, Source, User
from news_scraper.pipeline.health import Rate, SourceHealth, compute_health
from news_scraper.pipeline.retry import retry_article
from news_scraper.scheduler import SourceRunner
from news_scraper.settings import Settings, SourceConfig, load_sources


def _rate(r: Rate) -> dict:
    return {"num": r.num, "den": r.den, "pct": None if r.value is None else round(r.value * 100, 1)}


def _health(h: SourceHealth) -> dict:
    return {
        "status": h.status, "reasons": h.reasons, "window_days": h.days,
        "discovery_success": _rate(h.discovery_success), "fetch_success": _rate(h.fetch_success),
        "extraction_success": _rate(h.extraction_success), "validation_pass": _rate(h.validation_pass),
        "duplicate_rate": _rate(h.duplicate_rate), "new_urls": h.new_urls, "retries": h.retries,
        "last_success_at": h.last_success_at, "hours_since_success": h.hours_since_success,
        "consecutive_discovery_failures": h.consecutive_discovery_failures,
    }


def _article_summary(a: Article, slug: str) -> dict:
    return {"id": a.id, "source": slug, "title": a.title, "status": a.status, "failure_reason": a.failure_reason,
            "needs_review": a.needs_review, "published_at": a.published_at, "discovered_at": a.discovered_at,
            "retrieved_at": a.retrieved_at, "body_char_count": a.body_char_count,
            "source_url": a.source_url, "canonical_url": a.canonical_url}


def create_app(engine: Engine, settings: Settings,
               sources_loader: Callable[[], dict[str, SourceConfig]] | None = None,
               fetcher_factory: Callable[[SourceConfig], object] | None = None) -> FastAPI:
    """`sources_loader` and `fetcher_factory` exist so tests can inject a config and a fake HTTP server."""
    load = sources_loader or (lambda: load_sources(settings.sources_file))
    auth = Auth(engine, settings)
    app = FastAPI(title="News scraper inspection API", version="0.3.0",
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def prevent_caching(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Do not echo submitted credentials in validation errors.
        if request.url.path == "/auth/login":
            return JSONResponse({"detail": "Invalid login input"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    def current_user(token: str | None = Depends(session_cookie)) -> User:
        user = auth.user_for_token(token)
        if user is None:
            raise HTTPException(401, "Authentication required")
        return user

    def admin_user(user: User = Depends(current_user)) -> User:
        if user.role != "admin":
            raise HTTPException(403, "Administrator access required")
        return user

    @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
    def login_page(request: Request):
        if auth.user_for_token(request.cookies.get(COOKIE_NAME)):
            return RedirectResponse("/", status_code=303)
        return HTMLResponse(LOGIN_HTML)

    @app.post("/auth/login", dependencies=[Depends(auth.check_origin)])
    def login(credentials: LoginRequest, request: Request, response: Response) -> dict:
        token, user = auth.login(credentials, request)
        response.set_cookie(COOKIE_NAME, token, max_age=settings.auth_session_ttl_seconds,
                            httponly=True, secure=settings.auth_cookie_secure, samesite="strict", path="/")
        return {"username": user.username, "role": user.role}

    @app.post("/auth/logout", dependencies=[Depends(current_user), Depends(auth.check_origin)])
    def logout(request: Request, response: Response) -> dict:
        auth.revoke(request.cookies.get(COOKIE_NAME))
        response.delete_cookie(COOKIE_NAME, path="/", httponly=True,
                               secure=settings.auth_cookie_secure, samesite="strict")
        return {"message": "Signed out"}

    @app.get("/auth/me")
    def me(user: User = Depends(current_user)) -> dict:
        return {"username": user.username, "role": user.role}

    @app.get("/openapi.json", include_in_schema=False, dependencies=[Depends(admin_user)])
    def openapi_schema():
        return app.openapi()

    @app.get("/docs", include_in_schema=False, dependencies=[Depends(admin_user)])
    def docs():
        return get_swagger_ui_html(openapi_url="/openapi.json", title=app.title)

    @app.get("/redoc", include_in_schema=False, dependencies=[Depends(admin_user)])
    def redoc():
        return get_redoc_html(openapi_url="/openapi.json", title=app.title)

    runners: dict[str, SourceRunner] = {}
    runners_lock = threading.Lock()

    def runner_for(cfg: SourceConfig) -> SourceRunner:
        with runners_lock:
            if cfg.id not in runners:
                runners[cfg.id] = SourceRunner(engine, settings, cfg,
                                               fetcher=fetcher_factory(cfg) if fetcher_factory else None)
            return runners[cfg.id]

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def dashboard(request: Request):
        if auth.user_for_token(request.cookies.get(COOKIE_NAME)) is None:
            return RedirectResponse("/login", status_code=303)
        return HTMLResponse(DASHBOARD_HTML)

    @app.get("/sources", dependencies=[Depends(current_user)])
    def list_sources(days: int = Query(7, ge=1, le=90)) -> list[dict]:
        with Session(engine) as s:
            out = []
            for src in s.exec(select(Source).order_by(Source.slug)).all():
                counts = dict(s.exec(select(Article.status, func.count()).where(Article.source_id == src.id)
                                     .group_by(Article.status)).all())
                out.append({"slug": src.slug, "name": src.name, "homepage_url": src.homepage_url,
                            "is_active": src.is_active, "articles_by_status": counts,
                            "health": _health(compute_health(s, src.slug, days=days))})
            return out

    @app.get("/sources/{slug}/health", dependencies=[Depends(current_user)])
    def source_health(slug: str, days: int = Query(7, ge=1, le=90)) -> dict:
        with Session(engine) as s:
            h = compute_health(s, slug, days=days)
        if h is None:
            raise HTTPException(404, f"Unknown source {slug!r} (has it been run yet?)")
        return _health(h)

    @app.get("/articles", dependencies=[Depends(current_user)])
    def list_articles(source: str | None = None, status: str | None = None,
                      limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
        with Session(engine) as s:
            stmt = select(Article, Source.slug).join(Source, Source.id == Article.source_id)
            if source:
                stmt = stmt.where(Source.slug == source)
            if status:
                stmt = stmt.where(Article.status == status)
            total = s.exec(select(func.count()).select_from(stmt.subquery())).one()
            rows = s.exec(stmt.order_by(col(Article.id).desc()).limit(limit).offset(offset)).all()
            return {"total": total, "limit": limit, "offset": offset,
                    "items": [_article_summary(a, slug) for a, slug in rows]}

    @app.get("/articles/{article_id}", dependencies=[Depends(current_user)])
    def get_article(article_id: int, include_body: bool = False) -> dict:
        """Full article text is only returned with ?include_body=true (it is the publisher's content: keep it private)."""
        with Session(engine) as s:
            row = s.exec(select(Article, Source.slug).join(Source, Source.id == Article.source_id)
                         .where(Article.id == article_id)).first()
            if row is None:
                raise HTTPException(404, f"Article {article_id} not found")
            a, slug = row
            article_details = _article_summary(a, slug)
            article_details.update({
                "authors": json.loads(a.authors_json or "[]"), "language": a.language,
                "lead_image_url": a.lead_image_url, "content_hash": a.content_hash,
                "extraction_confidence": a.extraction_confidence, "extraction_method": a.extraction_method,
                "published_at_missing": a.published_at_missing, "canonical_missing": a.canonical_missing,
                "discovered_via": a.discovered_via
            })
            if include_body:
                article_details["body_text"] = a.body_text
            return article_details

    @app.get("/failures", dependencies=[Depends(current_user)])
    def list_failures(source: str | None = None, limit: int = Query(50, ge=1, le=200)) -> list[dict]:
        """Most recent failed pipeline stages (fetch, extract, validate, discovery), newest first."""
        with Session(engine) as s:
            stmt = (select(ExtractionRun, Source.slug).join(Source, Source.id == ExtractionRun.source_id)
                    .where(ExtractionRun.status == "failed"))
            if source:
                stmt = stmt.where(Source.slug == source)
            rows = s.exec(stmt.order_by(col(ExtractionRun.id).desc()).limit(limit)).all()
            return [{"id": r.id, "source": slug, "run_id": r.run_id, "stage": r.stage, "url": r.url,
                     "article_id": r.article_id, "error_class": r.error_class, "error_message": r.error_message,
                     "duration_ms": r.duration_ms, "created_at": r.created_at} for r, slug in rows]

    @app.post("/articles/{article_id}/retry", dependencies=[Depends(admin_user), Depends(auth.check_origin)])
    def retry(article_id: int) -> dict:
        """Re-fetch and re-process one failed / extraction_failed / needs_review article (1 to ~3 HTTP requests)."""
        with Session(engine) as s:
            slug = s.exec(select(Source.slug).join(Article, Article.source_id == Source.id)
                          .where(Article.id == article_id)).first()
        if slug is None:
            raise HTTPException(404, f"Article {article_id} not found")
        cfg = load().get(slug)
        if cfg is None:
            raise HTTPException(409, f"Source {slug!r} is not in sources.yaml any more, so its access rules are unknown")
        runner = runner_for(cfg)
        with runner.lock:  # Serialize retries for this source within the API process.
            try:
                return retry_article(engine, settings, cfg, article_id, fetcher=runner.fetcher)
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

    return app
