"""Engine creation and table initialisation."""
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import Engine, make_url
from sqlmodel import create_engine

from news_scraper.db.migration import require_current, upgrade_database


def get_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        return create_engine(url)
    if url.database and url.database != ":memory:" and not url.database.startswith("file:"):
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    # timeout: wait up to 30s for a lock instead of failing at once (the scheduler and the API share the file)
    engine = create_engine(url, connect_args={"timeout": 30})

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")  # readers (API) no longer block the writer (scheduler)
        cur.close()

    return engine


def init_db(engine: Engine) -> None:
    upgrade_database(engine)


def get_initialized_engine(database_url: str) -> Engine:
    engine = get_engine(database_url)
    try:
        init_db(engine)
    except Exception:
        engine.dispose()
        raise
    return engine


def get_ready_engine(database_url: str) -> Engine:
    engine = get_engine(database_url)
    try:
        require_current(engine)
    except Exception:
        engine.dispose()
        raise
    return engine
