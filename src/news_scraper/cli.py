"""Command line: init-db | run-once | show-articles | health | start-scheduler | serve"""
import argparse
import json
import sys
from dataclasses import asdict

from sqlmodel import Session, col, select

from news_scraper.db.models import Article, Source
from news_scraper.db.session import get_engine, init_db
from news_scraper.logging_config import setup_logging
from news_scraper.pipeline.health import compute_health
from news_scraper.pipeline.ingest import run_source
from news_scraper.settings import get_settings, load_sources


def cmd_init_db(_: argparse.Namespace) -> int:
    init_db(get_engine(get_settings().database_url))
    print("Database ready.")
    return 0


def cmd_run_once(args: argparse.Namespace) -> int:
    settings = get_settings()
    sources = load_sources(settings.sources_file)
    cfg = sources.get(args.source)
    if cfg is None or not cfg.enabled:
        print(f"Source {args.source!r} not found or disabled. Available: {', '.join(sources) or 'none'}")
        return 1
    engine = get_engine(settings.database_url)
    init_db(engine)  # idempotent
    stats = run_source(engine, settings, cfg, limit=args.limit)
    print(json.dumps(asdict(stats), indent=2))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    engine = get_engine(get_settings().database_url)
    with Session(engine) as session:
        src = session.exec(select(Source).where(Source.slug == args.source)).first()
        if src is None:
            print("Unknown source (has it been run yet?).")
            return 1
        rows = session.exec(select(Article).where(Article.source_id == src.id)
                            .order_by(col(Article.id).desc()).limit(args.limit)).all()
        print(f"{'id':>4}  {'status':<17} {'published':<10} {'chars':>6}  title")
        for a in rows:
            pub = a.published_at.date().isoformat() if a.published_at else "-"
            print(f"{a.id:>4}  {a.status:<17} {pub:<10} {a.body_char_count or 0:>6}  {(a.title or '')[:70]}")
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    engine = get_engine(get_settings().database_url)
    with Session(engine) as session:
        h = compute_health(session, args.source, days=args.days)
    if h is None:
        print("Unknown source (has it been run yet?).")
        return 1
    last = h.last_success_at.isoformat(timespec="seconds") + " UTC" if h.last_success_at else "never"
    print(f"Source: {h.source}   window: last {h.days} day(s)")
    print(f"Status: {h.status.upper()}" + (f"  ({'; '.join(h.reasons)})" if h.reasons else ""))
    print(f"  discovery success   {h.discovery_success}")
    print(f"  fetch success       {h.fetch_success}")
    print(f"  extraction success  {h.extraction_success}")
    print(f"  validation pass     {h.validation_pass}")
    print(f"  duplicate rate      {h.duplicate_rate}")
    print(f"  new URLs            {h.new_urls}")
    print(f"  retries             {h.retries}")
    print(f"  last valid article  {last}")
    print(f"  failed discovery runs in a row: {h.consecutive_discovery_failures}")
    return 0


def cmd_start_scheduler(args: argparse.Namespace) -> int:
    from news_scraper.scheduler import build_scheduler  # imported here so other commands work without APScheduler

    settings = get_settings()
    sources = load_sources(settings.sources_file)
    engine = get_engine(settings.database_url)
    init_db(engine)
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
    engine = get_engine(settings.database_url)
    init_db(engine)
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
