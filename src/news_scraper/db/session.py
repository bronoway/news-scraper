"""Engine creation and table initialisation."""
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import SQLModel, create_engine

from news_scraper.db import models  # noqa: F401  (importing registers the tables)


def get_engine(database_url: str) -> Engine:
    if not database_url.startswith("sqlite:///"):
        return create_engine(database_url)
    Path(database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    # timeout: wait up to 30s for a lock instead of failing at once (the scheduler and the API share the file)
    engine = create_engine(database_url, connect_args={"timeout": 30})

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")  # readers (API) no longer block the writer (scheduler)
        cur.close()

    return engine


def init_db(engine: Engine) -> None:
    SQLModel.metadata.create_all(engine)  # safe to run repeatedly; migrations come later


def get_initialized_engine(database_url: str) -> Engine:
    engine = get_engine(database_url)
    init_db(engine)
    return engine
