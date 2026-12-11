"""Command line: init-db | run-once | show-articles"""
import argparse
import json
import sys
from dataclasses import asdict

from sqlmodel import Session, col, select

from news_scraper.db.models import Article, Source
from news_scraper.db.sessions import get_engine, init_db
from news_scraper.logging_config import setup_logging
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
    args = parser.parse_args()
    setup_logging(get_settings().log_level)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())