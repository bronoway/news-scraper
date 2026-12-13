"""Commands for ingestion, inspection, scheduling and user management."""
import argparse
import getpass
import json
import signal
import sys
import warnings
from contextlib import redirect_stdout
from dataclasses import asdict

from sqlmodel import Session, col, select

from news_scraper.db.migration import DatabaseMigrationError, adopt_database, database_status
from news_scraper.db.models import Article
from news_scraper.db.queries import get_source_by_slug
from news_scraper.db.session import get_engine, get_initialized_engine, get_ready_engine
from news_scraper.logging_config import setup_logging
from news_scraper.pipeline.health import compute_health
from news_scraper.pipeline.ingest import run_source
from news_scraper.pipeline.quality import build_quality_report, format_quality_report
from news_scraper.settings import get_settings, load_sources


def cmd_init_db(_: argparse.Namespace) -> int:
    get_initialized_engine(get_settings().database_url).dispose()
    print("Database ready.")
    return 0


def cmd_db_status(_: argparse.Namespace) -> int:
    engine = get_engine(get_settings().database_url)
    try:
        print(json.dumps(database_status(engine), indent=2))
    finally:
        engine.dispose()
    return 0


def cmd_adopt_db(_: argparse.Namespace) -> int:
    engine = get_engine(get_settings().database_url)
    try:
        revision = adopt_database(engine)
        print(f"Adopted existing schema at {revision}. Run migrate to apply pending revisions.")
    finally:
        engine.dispose()
    return 0


def cmd_run_once(args: argparse.Namespace) -> int:
    settings = get_settings()
    if settings.embedded_scheduler:
        print("Use the embedded scheduler; stop the API and disable it for standalone collection.", file=sys.stderr)
        return 1
    sources = load_sources(settings.sources_file)
    cfg = sources.get(args.source)
    if cfg is None or not cfg.enabled:
        print(f"Source {args.source!r} not found or disabled. Available: {', '.join(sources) or 'none'}")
        return 1
    engine = get_ready_engine(settings.database_url)
    stats = run_source(engine, settings, cfg, limit=args.limit)
    print(json.dumps(asdict(stats), indent=2))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    engine = get_ready_engine(get_settings().database_url)
    with Session(engine) as session:
        src = get_source_by_slug(session, args.source)
        if src is None:
            print("Unknown source (has it been run yet?).")
            return 1
        rows = session.exec(select(Article).where(Article.source_id == src.id)
                            .order_by(col(Article.id).desc()).limit(args.limit)).all()
        print(f"{'id':>4}  {'status':<17} {'published':<10} {'chars':>6}  title")
        for article in rows:
            published = article.published_at.date().isoformat() if article.published_at else "-"
            print(
                f"{article.id:>4}  {article.status:<17} {published:<10} "
                f"{article.body_char_count or 0:>6}  {(article.title or '')[:70]}"
            )
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    engine = get_ready_engine(get_settings().database_url)
    with Session(engine) as session:
        health = compute_health(session, args.source, days=args.days)
    if health is None:
        print("Unknown source (has it been run yet?).")
        return 1
    last = health.last_success_at.isoformat(timespec="seconds") + " UTC" if health.last_success_at else "never"
    print(f"Source: {health.source}   window: last {health.days} day(s)")
    print(f"Status: {health.status.upper()}" + (f"  ({'; '.join(health.reasons)})" if health.reasons else ""))
    print(f"  discovery success   {health.discovery_success}")
    print(f"  fetch success       {health.fetch_success}")
    print(f"  extraction success  {health.extraction_success}")
    print(f"  validation pass     {health.validation_pass}")
    print(f"  duplicate rate      {health.duplicate_rate}")
    print(f"  new URLs            {health.new_urls}")
    print(f"  retries             {health.retries}")
    print(f"  last valid article  {last}")
    print(f"  failed discovery runs in a row: {health.consecutive_discovery_failures}")
    return 0



def cmd_health_report(args: argparse.Namespace) -> int:
    if not 1 <= args.days <= 90:
        print("Report window must be between 1 and 90 days", file=sys.stderr)
        return 1
    settings = get_settings()
    configs = load_sources(settings.sources_file)
    engine = get_ready_engine(settings.database_url)
    try:
        with Session(engine) as session:
            report = build_quality_report(session, configs, days=args.days)
        print(json.dumps(report, indent=2) if args.format == "json" else format_quality_report(report))
        return 0
    finally:
        engine.dispose()


def cmd_start_scheduler(args: argparse.Namespace) -> int:
    from news_scraper.scheduler import build_scheduler  # imported here so other commands work without APScheduler

    settings = get_settings()
    if settings.embedded_scheduler:
        print("Use the embedded scheduler; stop the API and disable it for standalone collection.", file=sys.stderr)
        return 1
    sources = load_sources(settings.sources_file)
    engine = get_ready_engine(settings.database_url)
    try:
        scheduler, runners = build_scheduler(engine, settings, sources, run_now=args.run_now)
    except ValueError as exc:  # bad cron string in sources.yaml
        print(exc)
        return 1
    jobs = scheduler.get_jobs()
    if not jobs:
        print("No schedulable endpoints (need an enabled source with an rss or sitemap endpoint).")
        return 1
    print(f"Scheduler starting with {len(jobs)} job(s); cron strings are read as UTC. Press Ctrl+C to stop.")
    for job in jobs:
        print(f"  - {job.name}")
    def stop_scheduler(signum, frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, stop_scheduler)
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        print("Scheduler stopped.")
    finally:
        signal.signal(signal.SIGTERM, previous)
        if scheduler.running:
            scheduler.shutdown(wait=True)
        for runner in runners.values():
            runner.close()
        engine.dispose()
    return 0


def cmd_user(args: argparse.Namespace) -> int:
    from sqlalchemy.exc import IntegrityError

    from news_scraper.auth import create_user, reset_password

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Password: ")
            confirmation = getpass.getpass("Confirm password: ")
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        print("A secure interactive password prompt is required.", file=sys.stderr)
        return 1
    if password != confirmation:
        print("Passwords do not match.", file=sys.stderr)
        return 1
    engine = get_ready_engine(get_settings().database_url)
    try:
        if args.command == "create-user":
            create_user(engine, args.username, password, args.role)
            print("User created.")
        else:
            reset_password(engine, args.username, password)
            print("Password updated. Existing sessions revoked.")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except IntegrityError:
        print("User could not be saved.", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from news_scraper.api import create_app
    from news_scraper.auth import validate_auth_settings

    settings = get_settings()
    try:
        validate_auth_settings(settings)
        settings.validate_deployment()
        if not settings.auth_cookie_secure and args.host not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("Insecure session cookies require a loopback bind address")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    engine = get_ready_engine(settings.database_url)
    print(f"Dashboard: {settings.auth_origin}/   API docs: {settings.auth_origin}/docs")
    uvicorn.run(create_app(engine, settings), host=args.host, port=args.port, workers=1,
                log_config=None, access_log=False, proxy_headers=bool(settings.proxy_ips),
                forwarded_allow_ips=settings.proxy_ips)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="news_scraper")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db", help="initialize or upgrade the database").set_defaults(func=cmd_init_db)
    sub.add_parser("migrate", help="apply pending database revisions").set_defaults(func=cmd_init_db)
    sub.add_parser("db-status", help="display the database revision").set_defaults(func=cmd_db_status)
    sub.add_parser("adopt-db", help="record the revision of a validated legacy database").set_defaults(func=cmd_adopt_db)
    run = sub.add_parser("run-once")
    run.add_argument("--source", required=True)
    run.add_argument("--limit", type=int, default=None, help="max NEW articles to fetch this run")
    run.set_defaults(func=cmd_run_once)
    show = sub.add_parser("show-articles")
    show.add_argument("--source", required=True)
    show.add_argument("--limit", type=int, default=20)
    show.set_defaults(func=cmd_show)
    health = sub.add_parser("health")
    health.add_argument("--source", required=True)
    health.add_argument("--days", type=int, default=7)
    health.set_defaults(func=cmd_health)
    report = sub.add_parser("health-report", help="report quality across configured and stored sources")
    report.add_argument("--days", type=int, default=1)
    report.add_argument("--format", choices=("text", "json"), default="text")
    report.set_defaults(func=cmd_health_report)
    sched = sub.add_parser("start-scheduler", help="run the scheduled jobs until Ctrl+C")
    sched.add_argument("--run-now", action="store_true", help="also run every job once immediately at startup")
    sched.set_defaults(func=cmd_start_scheduler)
    create = sub.add_parser("create-user", help="create a user with an interactive password prompt")
    create.add_argument("--username", required=True)
    create.add_argument("--role", choices=("admin", "viewer"), required=True)
    create.set_defaults(func=cmd_user)
    reset = sub.add_parser("reset-password", help="reset a user password and revoke existing sessions")
    reset.add_argument("--username", required=True)
    reset.set_defaults(func=cmd_user)
    serve = sub.add_parser("serve", help="start the authenticated inspection API and dashboard")
    serve.add_argument("--host", default="127.0.0.1", help="keep 127.0.0.1 unless you know why you need otherwise")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)
    args = parser.parse_args()
    if args.command == "health-report":
        # The logger captures its stream at setup; reserve stdout for the report.
        with redirect_stdout(sys.stderr):
            setup_logging(get_settings().log_level)
    else:
        setup_logging(get_settings().log_level)
    try:
        return args.func(args)
    except DatabaseMigrationError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
