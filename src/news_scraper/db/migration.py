"""Versioned schema upgrades and explicit, validated legacy adoption."""
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Connection, Engine

NEWS_REVISION = "0001_initial_news"
AUTH_REVISION = "0002_authentication"
NEWS_TABLES = {"sources", "source_endpoints", "articles", "article_raw_html", "extraction_runs"}
AUTH_TABLES = {"users", "auth_sessions"}


class DatabaseMigrationError(RuntimeError):
    pass


def migration_config(connection: Connection | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def expected_revision() -> str:
    head = ScriptDirectory.from_config(migration_config()).get_current_head()
    if head is None:
        raise DatabaseMigrationError("No application migration revisions found")
    return head


def _check_sqlite(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        raise DatabaseMigrationError("Managed database migrations currently support SQLite only")


@contextmanager
def _migration_transaction(engine: Engine):
    _check_sqlite(engine)
    with engine.begin() as connection:
        # Acquire the write lock before inspection and make SQLite DDL transactional.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        yield connection


def _tables(connection: Connection) -> set[str]:
    return set(inspect(connection).get_table_names()) - {"alembic_version"}


def _heads(connection: Connection) -> tuple[str, ...]:
    return MigrationContext.configure(connection).get_current_heads()


def _check_foreign_keys(connection: Connection) -> None:
    violation = connection.exec_driver_sql("PRAGMA foreign_key_check").first()
    if violation is not None:
        raise DatabaseMigrationError("Database contains foreign-key violations; repair a backed-up copy before migration")


def _schema_objects(connection: Connection) -> set[tuple[str, str, str]]:
    # Also detect views, triggers and expression indexes not reflected by the inspector.
    rows = connection.exec_driver_sql(
        "SELECT type, name, tbl_name FROM sqlite_master "
        "WHERE type IN ('view', 'trigger', 'index') AND name NOT GLOB 'sqlite_*'"
    )
    return {tuple(row) for row in rows if row[2] != "alembic_version"}


def _table_signature(connection: Connection, table: str) -> dict:
    inspector = inspect(connection)
    columns = [
        (col["name"], str(col["type"].compile(dialect=connection.dialect)), col["nullable"],
         col.get("default"), col.get("computed"), col.get("identity"))
        for col in inspector.get_columns(table)
    ]
    pk = inspector.get_pk_constraint(table)
    unique = {(item.get("name"), tuple(item["column_names"]))
              for item in inspector.get_unique_constraints(table)}
    foreign = {
        (item.get("name"), tuple(item["constrained_columns"]), item.get("referred_schema"),
         item["referred_table"], tuple(item["referred_columns"]), tuple(sorted(item.get("options", {}).items())))
        for item in inspector.get_foreign_keys(table)
    }
    indexes = {
        (item["name"], tuple(item["column_names"]), bool(item["unique"]),
         tuple(sorted((key, str(value)) for key, value in item.get("dialect_options", {}).items())))
        for item in inspector.get_indexes(table)
    }
    checks = {(item.get("name"), item["sqltext"]) for item in inspector.get_check_constraints(table)}
    # SQLite reflection alone can miss indexed column collations or sort directions.
    index_details = set()
    for name, unique_flag, origin, partial in connection.exec_driver_sql(
        'SELECT name, "unique", origin, partial FROM pragma_index_list(?)', (table,)
    ):
        columns_detail = tuple(tuple(row) for row in connection.exec_driver_sql(
            'SELECT cid, name, "desc", coll, key FROM pragma_index_xinfo(?) ORDER BY seqno', (name,)
        ))
        index_details.add((name if origin == "c" else None, unique_flag, origin, partial, columns_detail))
    ddl = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).scalar_one()
    table_options = " ".join(ddl.rsplit(")", 1)[-1].upper().strip(" ;").split())
    return {"columns": columns, "primary key": (pk.get("name"), tuple(pk["constrained_columns"])),
            "unique constraints": unique, "foreign keys": foreign, "indexes": indexes,
            "check constraints": checks, "index details": index_details,
            "table options": table_options}


def _validate_schema(connection: Connection, revision: str) -> None:
    # Compare to immutable revisions, not current models that may evolve in later releases.
    reference = create_engine("sqlite://")
    try:
        with reference.begin() as expected:
            command.upgrade(migration_config(expected), revision)
            expected_tables = _tables(expected)
            if _tables(connection) != expected_tables:
                raise DatabaseMigrationError("Existing table set does not match the expected revision")
            if _schema_objects(connection) != _schema_objects(expected):
                raise DatabaseMigrationError("Existing indexes, views or triggers do not match the expected revision")
            for table in sorted(expected_tables):
                actual_signature = _table_signature(connection, table)
                expected_signature = _table_signature(expected, table)
                for feature, value in expected_signature.items():
                    if actual_signature[feature] != value:
                        raise DatabaseMigrationError(f"Schema mismatch in {table}: {feature}")
    finally:
        reference.dispose()


def database_status(engine: Engine) -> dict:
    _check_sqlite(engine)
    with engine.connect() as connection:
        heads = _heads(connection)
        head = expected_revision()
        if heads == (head,):
            status = "current"
        elif heads:
            status = "outdated"
        elif _tables(connection) or _schema_objects(connection):
            status = "unversioned"
        else:
            status = "empty"
        return {"status": status, "installed": list(heads), "expected": head}


def require_current(engine: Engine) -> None:
    status = database_status(engine)
    if status["status"] != "current":
        if status["status"] == "unversioned":
            raise DatabaseMigrationError("Unversioned database: back it up and run adopt-db, then migrate")
        raise DatabaseMigrationError("Database is not at the required revision; run migrate before starting the application")


def upgrade_database(engine: Engine) -> None:
    with _migration_transaction(engine) as connection:
        heads = _heads(connection)
        if not heads and (_tables(connection) or _schema_objects(connection)):
            raise DatabaseMigrationError("Unversioned database: back it up and run adopt-db before migrate")
        if len(heads) > 1:
            raise DatabaseMigrationError("Multiple migration heads found; manual review required")
        if heads:
            revisions = ScriptDirectory.from_config(migration_config())
            if heads[0] not in {revision.revision for revision in revisions.walk_revisions()}:
                raise DatabaseMigrationError("Unknown installed revision; manual review required")
            _validate_schema(connection, heads[0])
        _check_foreign_keys(connection)
        command.upgrade(migration_config(connection), "head")
        _check_foreign_keys(connection)


def adopt_database(engine: Engine) -> str:
    with _migration_transaction(engine) as connection:
        if "alembic_version" in inspect(connection).get_table_names():
            raise DatabaseMigrationError("Database already has migration metadata; use db-status and migrate")
        tables = _tables(connection)
        if tables == NEWS_TABLES:
            revision = NEWS_REVISION
        elif tables == NEWS_TABLES | AUTH_TABLES:
            revision = AUTH_REVISION
        else:
            raise DatabaseMigrationError("Unrecognized or partial legacy schema; no revision recorded")
        _validate_schema(connection, revision)
        _check_foreign_keys(connection)
        command.stamp(migration_config(connection), revision)
        return revision
