import sqlite3
import time

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel, Session, select

from news_scraper.db.migration import (
    AUTH_REVISION, AUTH_TABLES, NEWS_REVISION, NEWS_TABLES, DatabaseMigrationError,
    adopt_database, database_status, migration_config, require_current, upgrade_database,
)
from news_scraper.db.models import Article, ArticleRawHtml, AuthSession, ExtractionRun, Source, SourceEndpoint, User
from news_scraper.db.session import get_engine, get_initialized_engine, get_ready_engine


def legacy_database(tmp_path, include_auth=True):
    engine = get_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    tables = [table for table in SQLModel.metadata.sorted_tables
              if include_auth or table.name in NEWS_TABLES]
    SQLModel.metadata.create_all(engine, tables=tables)
    with Session(engine) as session:
        source = Source(slug="legacy", name="Example", homepage_url="https://example.test", language="en")
        session.add(source)
        session.flush()
        session.add(SourceEndpoint(source_id=source.id, endpoint_type="rss", url="https://example.test/feed",
                                   schedule_cron="0 * * * *"))
        article = Article(source_id=source.id, source_url="https://example.test/article",
                          url_hash="synthetic-url-hash", publisher="Example", title="Synthetic article",
                          body_text="Synthetic article body", discovered_via="rss", status="extracted")
        session.add(article)
        session.flush()
        session.add(ArticleRawHtml(article_id=article.id, html_sha256="synthetic", html_gzip=b"fixture"))
        session.add(ExtractionRun(source_id=source.id, article_id=article.id, run_id="legacy-run",
                                   stage="store", status="success"))
        if include_auth:
            user = User(username="legacy-user", password_hash="synthetic-test-hash", role="admin")
            session.add(user)
            session.flush()
            session.add(AuthSession(token_hash="synthetic-token", user_id=user.id,
                                    created_at=int(time.time()), expires_at=int(time.time()) + 3600))
        session.commit()
    return engine


def snapshot(engine, table_names):
    with engine.connect() as connection:
        return {name: connection.execute(text(f'SELECT * FROM "{name}"')).all() for name in sorted(table_names)}


def test_fresh_migration_matches_models_and_is_repeatable(tmp_path):
    engine = get_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    assert database_status(engine)["status"] == "empty"
    upgrade_database(engine)
    assert database_status(engine) == {"status": "current", "installed": [AUTH_REVISION], "expected": AUTH_REVISION}
    assert set(inspect(engine).get_table_names()) == NEWS_TABLES | AUTH_TABLES | {"alembic_version"}
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True, "compare_server_default": True})
        assert compare_metadata(context, SQLModel.metadata) == []
    upgrade_database(engine)
    require_current(engine)


@pytest.mark.parametrize("include_auth,expected", [(False, NEWS_REVISION), (True, AUTH_REVISION)])
def test_adopt_preserves_all_existing_rows(tmp_path, include_auth, expected):
    engine = legacy_database(tmp_path, include_auth)
    tables = NEWS_TABLES | AUTH_TABLES if include_auth else NEWS_TABLES
    data = snapshot(engine, tables)
    assert database_status(engine)["status"] == "unversioned"
    with pytest.raises(DatabaseMigrationError, match="adopt-db"):
        upgrade_database(engine)
    assert "alembic_version" not in inspect(engine).get_table_names()
    assert adopt_database(engine) == expected
    assert database_status(engine)["installed"] == [expected]
    assert snapshot(engine, tables) == data
    upgrade_database(engine)
    assert database_status(engine)["status"] == "current"
    assert snapshot(engine, tables) == data
    with Session(engine) as session:
        assert session.exec(select(Article)).one().title == "Synthetic article"


def test_partial_schema_rejected(tmp_path):
    engine = get_engine(f"sqlite:///{tmp_path / 'partial.db'}")
    Source.__table__.create(engine)
    with pytest.raises(DatabaseMigrationError, match="partial"):
        adopt_database(engine)
    assert set(inspect(engine).get_table_names()) == {"sources"}


@pytest.mark.parametrize("statement", [
    "DROP INDEX ix_sources_slug",
    "ALTER TABLE articles ADD COLUMN unexpected VARCHAR",
    "CREATE TRIGGER extra_trigger AFTER INSERT ON articles BEGIN SELECT 1; END",
    "CREATE VIEW extra_view AS SELECT id FROM sources",
])
def test_modified_legacy_schema_rejected(tmp_path, statement):
    engine = legacy_database(tmp_path)
    with engine.begin() as connection:
        connection.exec_driver_sql(statement)
    with pytest.raises(DatabaseMigrationError, match="match|mismatch"):
        adopt_database(engine)
    assert "alembic_version" not in inspect(engine).get_table_names()
    with Session(engine) as session:
        assert session.exec(select(Article)).one().title == "Synthetic article"


def test_incompatible_constraint_rejected(tmp_path):
    engine = legacy_database(tmp_path, include_auth=False)
    # Replace one empty test table with a schema that lacks the expected unique constraint.
    with engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM source_endpoints")
        connection.exec_driver_sql("DROP TABLE source_endpoints")
        connection.exec_driver_sql(
            "CREATE TABLE source_endpoints (id INTEGER NOT NULL PRIMARY KEY, source_id INTEGER NOT NULL, "
            "endpoint_type VARCHAR NOT NULL, url VARCHAR NOT NULL, schedule_cron VARCHAR NOT NULL, "
            "is_active BOOLEAN NOT NULL, last_success_at DATETIME, last_attempt_at DATETIME, "
            "consecutive_failures INTEGER NOT NULL, FOREIGN KEY(source_id) REFERENCES sources(id))"
        )
    with pytest.raises(DatabaseMigrationError, match="unique constraints"):
        adopt_database(engine)
    assert "alembic_version" not in inspect(engine).get_table_names()


def test_orphaned_rows_rejected_without_repair(tmp_path):
    engine = legacy_database(tmp_path, include_auth=False)
    # Simulate data written by the old app while FK enforcement was disabled.
    with sqlite3.connect(tmp_path / "legacy.db") as raw:
        raw.execute("UPDATE articles SET source_id = 999")
    with pytest.raises(DatabaseMigrationError, match="foreign-key violations"):
        adopt_database(engine)
    assert "alembic_version" not in inspect(engine).get_table_names()
    with Session(engine) as session:
        assert session.exec(select(Article)).one().source_id == 999


def test_foreign_keys_enforced_for_application_connections(tmp_path):
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'fk.db'}")
    with Session(engine) as session:
        session.add(SourceEndpoint(source_id=999, endpoint_type="rss", url="https://example.test",
                                   schedule_cron="0 * * * *"))
        with pytest.raises(IntegrityError):
            session.commit()


def test_downgrade_and_upgrade_disposable_data(tmp_path):
    engine = legacy_database(tmp_path)
    adopt_database(engine)
    news_data = snapshot(engine, NEWS_TABLES)
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        command.downgrade(migration_config(connection), NEWS_REVISION)
    assert database_status(engine)["status"] == "outdated"
    assert not AUTH_TABLES.intersection(inspect(engine).get_table_names())
    assert snapshot(engine, NEWS_TABLES) == news_data
    with pytest.raises(DatabaseMigrationError, match="migrate"):
        require_current(engine)
    upgrade_database(engine)
    assert snapshot(engine, NEWS_TABLES) == news_data

    # Full rollback is destructive; this path is exercised only on the disposable test database.
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        command.downgrade(migration_config(connection), "base")
    assert database_status(engine)["status"] == "empty"
    upgrade_database(engine)
    require_current(engine)


def test_unknown_revision_rejected(tmp_path):
    engine = get_initialized_engine(f"sqlite:///{tmp_path / 'unknown.db'}")
    with engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'unknown_revision'"))
    with pytest.raises(DatabaseMigrationError, match="Unknown installed revision"):
        upgrade_database(engine)
    assert database_status(engine)["installed"] == ["unknown_revision"]


def test_startup_requires_explicit_migration(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'uninitialized.db'}"
    with pytest.raises(DatabaseMigrationError, match="migrate"):
        get_ready_engine(database_url)
    engine = get_engine(database_url)
    assert inspect(engine).get_table_names() == []
    upgrade_database(engine)
    engine.dispose()
    ready = get_ready_engine(database_url)
    assert database_status(ready)["status"] == "current"
    ready.dispose()
