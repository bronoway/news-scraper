"""Authenticated inspection API and monitoring dashboard."""
from __future__ import annotations

import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from datetime import timezone
from typing import Callable
from urllib.parse import urlsplit

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.base import STATE_PAUSED, STATE_RUNNING

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import func, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from news_scraper.auth import Auth, COOKIE_NAME, LoginRequest, session_cookie
from news_scraper.dashboard import DASHBOARD_HTML, LOGIN_HTML, WEB_ROOT
from news_scraper.db.models import Article, ExtractionRun, Source, SourceEndpoint, User, utcnow
from news_scraper.pipeline.health import Rate, SourceHealth, compute_health
from news_scraper.pipeline.retry import retry_article
from news_scraper.scheduler import SourceRunner, build_scheduler
from news_scraper.settings import Settings, SourceConfig, load_sources


log = logging.getLogger(__name__)


def _content_security_policy(interactive_docs: bool = False) -> str:
    if interactive_docs:
        scripts = "'self' 'unsafe-inline' https://cdn.jsdelivr.net"
        styles = "'self' 'unsafe-inline' https://cdn.jsdelivr.net"
    else:
        scripts = styles = "'self'"
    return (f"default-src 'none'; script-src {scripts}; style-src {styles}; "
            "connect-src 'self'; img-src 'self' data: https://fastapi.tiangolo.com; "
            "font-src 'self' data:; base-uri 'none'; object-src 'none'; "
            "frame-ancestors 'none'; form-action 'self'")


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


def _excerpt(body: str | None) -> str | None:
    excerpt = " ".join((body or "").split())
    if len(excerpt) > 200:
        excerpt = excerpt[:199].rstrip() + "…"
    return excerpt or None


def _article_summary(a: Article, slug: str, *, admin: bool) -> dict:
    result = {"id": a.id, "source": slug, "title": a.title, "status": a.status,
            "needs_review": a.needs_review, "published_at": a.published_at, "discovered_at": a.discovered_at,
            "retrieved_at": a.retrieved_at, "body_char_count": a.body_char_count,
            "source_url": a.source_url, "canonical_url": a.canonical_url,
            "excerpt": _excerpt(a.body_text), "lead_image_url": a.lead_image_url}
    if admin:
        result["failure_reason"] = a.failure_reason
    return result


def create_app(engine: Engine, settings: Settings,
               sources_loader: Callable[[], dict[str, SourceConfig]] | None = None,
               fetcher_factory: Callable[[SourceConfig], object] | None = None) -> FastAPI:
    """`sources_loader` and `fetcher_factory` exist so tests can inject a config and a fake HTTP server."""
    load = sources_loader or (lambda: load_sources(settings.sources_file))
    settings.validate_deployment()
    auth = Auth(engine, settings)
    runners: dict[str, SourceRunner] = {}
    runners_lock = threading.Lock()
    active_sources: dict[str, SourceConfig] | None = None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal active_sources
        scheduler = None
        try:
            if settings.embedded_scheduler:
                active_sources = load()
                scheduler, scheduled_runners = build_scheduler(
                    engine, settings, active_sources, scheduler=BackgroundScheduler(timezone="UTC"),
                    fetcher_factory=fetcher_factory,
                )
                runners.update(scheduled_runners)
                if not scheduler.get_jobs():
                    raise ValueError("Embedded scheduler requires at least one enabled RSS or sitemap endpoint")
                scheduler.start()
                log.info("embedded_scheduler_started")
            app.state.scheduler = scheduler
            yield
        finally:
            try:
                if scheduler is not None and scheduler.running:
                    await run_in_threadpool(scheduler.shutdown, wait=True)
                    log.info("embedded_scheduler_stopped")
            finally:
                for runner in runners.values():
                    runner.close()
                runners.clear()
                active_sources = None
                app.state.scheduler = None
                engine.dispose()

    app = FastAPI(title="News scraper inspection API", version="0.3.0", debug=False,
                  docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/assets", StaticFiles(directory=WEB_ROOT / "assets"), name="assets")
    app.state.scheduler = None
    app.state.source_runners = runners
    production = settings.environment == "production"
    if production:
        app.add_middleware(TrustedHostMiddleware,
                           allowed_hosts=[urlsplit(settings.auth_origin).hostname, "127.0.0.1", "localhost"],
                           www_redirect=False)
    app_policy = _content_security_policy()
    docs_policy = _content_security_policy(interactive_docs=True)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        started = time.perf_counter()
        if production and request.url.scheme != "https" and request.url.path != "/healthz":
            response = JSONResponse({"detail": "HTTPS required"}, status_code=400)
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            docs_policy if settings.api_docs_enabled and request.url.path in ("/docs", "/redoc") else app_policy
        )
        if production and request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        route = request.scope.get("route")
        log.info("http_request", extra={"method": request.method, "path": getattr(route, "path", "unmatched"),
                                         "status": response.status_code,
                                         "duration_ms": int((time.perf_counter() - started) * 1000)})
        return response

    @app.get("/healthz", include_in_schema=False)
    def healthz(request: Request):
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except SQLAlchemyError:
            return JSONResponse({"status": "unhealthy"}, status_code=503)
        scheduler = request.app.state.scheduler
        if settings.embedded_scheduler and (scheduler is None or not scheduler.running):
            return JSONResponse({"status": "unhealthy"}, status_code=503)
        return {"status": "ok"}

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
        if not settings.api_docs_enabled:
            raise HTTPException(404, "Not found")
        return get_swagger_ui_html(openapi_url="/openapi.json", title=app.title)

    @app.get("/redoc", include_in_schema=False, dependencies=[Depends(admin_user)])
    def redoc():
        if not settings.api_docs_enabled:
            raise HTTPException(404, "Not found")
        return get_redoc_html(openapi_url="/openapi.json", title=app.title, with_google_fonts=False)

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
        docs_path = "/docs" if settings.api_docs_enabled else "/openapi.json"
        return HTMLResponse(DASHBOARD_HTML.replace("__API_DOCS_PATH__", docs_path))

    @app.get("/sources")
    def list_sources(days: int = Query(7, ge=1, le=90), user: User = Depends(current_user)) -> list[dict]:
        with Session(engine) as s:
            out = []
            for src in s.exec(select(Source).order_by(Source.slug)).all():
                source = {"slug": src.slug, "name": src.name, "homepage_url": src.homepage_url,
                          "is_active": src.is_active}
                if user.role == "admin":
                    source["articles_by_status"] = dict(s.exec(
                        select(Article.status, func.count()).where(Article.source_id == src.id)
                        .group_by(Article.status)).all())
                    source["health"] = _health(compute_health(s, src.slug, days=days))
                out.append(source)
            return out

    @app.get("/sources/{slug}/health", dependencies=[Depends(admin_user)])
    def source_health(slug: str, days: int = Query(7, ge=1, le=90)) -> dict:
        with Session(engine) as s:
            h = compute_health(s, slug, days=days)
        if h is None:
            raise HTTPException(404, f"Unknown source {slug!r} (has it been run yet?)")
        return _health(h)

    @app.get("/stats/summary", dependencies=[Depends(admin_user)])
    def stats_summary() -> dict:
        now = utcnow()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        with Session(engine) as s:
            counts = dict(s.exec(select(Article.status, func.count()).group_by(Article.status)).all())
            extracted_today = s.exec(select(func.count()).select_from(Article).where(
                Article.status == "extracted", Article.retrieved_at >= midnight, Article.retrieved_at <= now)).one()
            sources = s.exec(select(func.count()).select_from(Source)).one()
            active_sources_count = s.exec(select(func.count()).select_from(Source).where(Source.is_active)).one()
            failures = s.exec(select(func.count()).select_from(ExtractionRun).where(
                ExtractionRun.status == "failed")).one()
        return {"generated_at": now, "articles_total": sum(counts.values()), "articles_by_status": counts,
                "articles_extracted_today": extracted_today, "sources_total": sources,
                "sources_active": active_sources_count, "failed_stage_events": failures}

    @app.get("/scheduler/status", dependencies=[Depends(admin_user)])
    def scheduler_status(request: Request) -> dict:
        """Report embedded jobs and persisted discovery timestamps without starting collection."""
        scheduler = request.app.state.scheduler
        if not settings.embedded_scheduler:
            scheduler_state = "disabled"
        elif scheduler is not None and scheduler.state == STATE_RUNNING:
            scheduler_state = "running"
        elif scheduler is not None and scheduler.state == STATE_PAUSED:
            scheduler_state = "paused"
        else:
            scheduler_state = "unavailable"

        # SQLite stores these UTC timestamps without a timezone offset.
        def timestamp(value):
            return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value

        with Session(engine) as session:
            rows = session.exec(select(Source.slug, SourceEndpoint).join(SourceEndpoint,
                                SourceEndpoint.source_id == Source.id)
                                .order_by(Source.slug, SourceEndpoint.endpoint_type, SourceEndpoint.url)).all()
            discovery = [{"source": slug, "endpoint_type": ep.endpoint_type, "endpoint_url": ep.url,
                          "last_discovery_attempt_at": timestamp(ep.last_attempt_at),
                          "last_successful_discovery_at": timestamp(ep.last_success_at)} for slug, ep in rows]
        history_by_endpoint = {(row["source"], row["endpoint_type"], row["endpoint_url"]): row for row in discovery}
        jobs = []
        if scheduler_state in ("running", "paused"):
            for job in sorted(scheduler.get_jobs(), key=lambda item: item.id):
                runner = getattr(job.func, "__self__", None)
                if not isinstance(runner, SourceRunner) or not job.args:
                    continue
                ep = job.args[0]
                history = history_by_endpoint.get((runner.cfg.id, ep.type, ep.url), {})
                jobs.append({"source": runner.cfg.id, "endpoint_type": ep.type, "endpoint_url": ep.url,
                             "schedule": ep.schedule,
                             "next_run_at": job.next_run_time if scheduler_state == "running" else None,
                             "last_discovery_attempt_at": history.get("last_discovery_attempt_at"),
                             "last_successful_discovery_at": history.get("last_successful_discovery_at"),
                             **runner.run_snapshot(ep)})
        return {"generated_at": utcnow(), "enabled": settings.embedded_scheduler,
                "state": scheduler_state, "jobs": jobs, "discovery_history": discovery}

    @app.get("/articles")
    def list_articles(source: str | None = None, status: str | None = None,
                      limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                      q: str | None = Query(None, max_length=200), user: User = Depends(current_user)) -> dict:
        with Session(engine) as s:
            stmt = select(Article, Source.slug).join(Source, Source.id == Article.source_id)
            if source:
                stmt = stmt.where(Source.slug == source)
            if status:
                stmt = stmt.where(Article.status == status)
            if q and q.strip():
                stmt = stmt.where(col(Article.title).icontains(q.strip(), autoescape=True))
            total = s.exec(select(func.count()).select_from(stmt.subquery())).one()
            rows = s.exec(stmt.order_by(col(Article.id).desc()).limit(limit).offset(offset)).all()
            return {"total": total, "limit": limit, "offset": offset,
                    "items": [_article_summary(a, slug, admin=user.role == "admin") for a, slug in rows]}

    @app.get("/articles/{article_id}")
    def get_article(article_id: int, include_body: bool = False, user: User = Depends(current_user)) -> dict:
        """Only administrators may request the stored full article text."""
        if include_body and user.role != "admin":
            raise HTTPException(403, "Administrator access required")
        with Session(engine) as s:
            row = s.exec(select(Article, Source.slug).join(Source, Source.id == Article.source_id)
                         .where(Article.id == article_id)).first()
            if row is None:
                raise HTTPException(404, f"Article {article_id} not found")
            a, slug = row
            article_details = _article_summary(a, slug, admin=user.role == "admin")
            article_details.update({
                "authors": json.loads(a.authors_json or "[]"), "language": a.language,
                "content_hash": a.content_hash,
                "extraction_confidence": a.extraction_confidence, "extraction_method": a.extraction_method,
                "published_at_missing": a.published_at_missing, "canonical_missing": a.canonical_missing,
                "discovered_via": a.discovered_via
            })
            if include_body:
                article_details["body_text"] = a.body_text
            return article_details

    @app.get("/failures", dependencies=[Depends(admin_user)])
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
        cfg = (active_sources if active_sources is not None else load()).get(slug)
        if cfg is None or (settings.embedded_scheduler and not cfg.enabled):
            raise HTTPException(409, f"Source {slug!r} is not in sources.yaml any more, so its access rules are unknown")
        runner = runner_for(cfg)
        with runner.lock:  # Shares the lock with the embedded scheduler.
            try:
                return retry_article(engine, settings, cfg, article_id, fetcher=runner.fetcher)
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

    return app
