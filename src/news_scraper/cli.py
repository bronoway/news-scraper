"""Command line: init-db | run-once | show-articles | health | start-scheduler | serve"""
import argparse
import json
import sys
from dataclasses import asdict

from sqlmodel import Session, col, select

from news_scraper.db.models import Article
from news_scraper.db.queries import get_source_by_slug
from news_scraper.db.session import get_engine, get_initialized_engine
from news_scraper.logging_config import setup_logging
from news_scraper.pipeline.health import compute_health
from news_scraper.pipeline.ingest import run_source
from news_scraper.settings import get_settings, load_sources


def cmd_init_db(_: argparse.Namespace) -> int:
    get_initialized_engine(get_settings().database_url)
    print("Database ready.")
    return 0


def cmd_run_once(args: argparse.Namespace) -> int:
    settings = get_settings()
    sources = load_sources(settings.sources_file)
    cfg = sources.get(args.source)
    if cfg is None or not cfg.enabled:
        print(f"Source {args.source!r} not found or disabled. Available: {', '.join(sources) or 'none'}")
        return 1
    engine = get_initialized_engine(settings.database_url)
    stats = run_source(engine, settings, cfg, limit=args.limit)
    print(json.dumps(asdict(stats), indent=2))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    engine = get_engine(get_settings().database_url)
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
    engine = get_engine(get_settings().database_url)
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


def cmd_start_scheduler(args: argparse.Namespace) -> int:
    from news_scraper.scheduler import build_scheduler  # imported here so other commands work without APScheduler

    settings = get_settings()
    sources = load_sources(settings.sources_file)
    engine = get_initialized_engine(settings.database_url)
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
    try:
        scheduler.start()  # blocks until Ctrl+C
    except (KeyboardInterrupt, SystemExit):
        print("Scheduler stopped.")
    finally:
        for runner in runners.values():
            runner.close()
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from news_scraper.api import create_app

    settings = get_settings()
    engine = get_initialized_engine(settings.database_url)
    print(f"Dashboard: http://{args.host}:{args.port}/   API docs: http://{args.host}:{args.port}/docs")
    uvicorn.run(create_app(engine, settings), host=args.host, port=args.port, log_level="info")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="news_scraper")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db").set_defaults(func=cmd_init_db)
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
    sched = sub.add_parser("start-scheduler", help="run the scheduled jobs until Ctrl+C")
    sched.add_argument("--run-now", action="store_true", help="also run every job once immediately at startup")
    sched.set_defaults(func=cmd_start_scheduler)
    serve = sub.add_parser("serve", help="start the inspection API and dashboard (local use, no login)")
    serve.add_argument("--host", default="127.0.0.1", help="keep 127.0.0.1 unless you know why you need otherwise")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)
    args = parser.parse_args()
    setup_logging(get_settings().log_level)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
