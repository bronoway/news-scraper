# Database migrations

SQLite is the supported database for the single-server deployment. Alembic
tracks schema versions in the alembic_version table. The existing model schema
is unchanged; SQLite foreign-key enforcement is now enabled on application
connections.

## Initial revisions

- 0001_initial_news: sources, source_endpoints, articles, article_raw_html,
  extraction_runs.
- 0002_authentication: users and auth_sessions.

Revision files contain fixed column and constraint definitions. They are
packaged with the application, independently of the current working directory.

## Local development

Install dependencies, then initialize a fresh database:

```bash
uv sync --locked --extra dev
uv run --no-sync python -m news_scraper.cli migrate
uv run --no-sync python -m news_scraper.cli db-status
```

The init-db command is an alias for migrate. Existing versioned databases
are upgraded in order. Starting the server, reading or scraping articles,
or provisioning accounts requires a database at the current revision. Normal
runtime commands do not apply schema changes automatically.

Commands read NEWS_DATABASE_URL (default sqlite:///data/news.db). When using
a customized .env, pass --env-file .env to uv run before the command.
db-status reports the recorded revision, not a full schema audit; opening a
missing SQLite path may create an empty file.

## Adopting an existing unversioned database

Stop the service and any standalone scraper. Back up the SQLite file before
adopting or upgrading it. For a default local database, the following uses
SQLite's backup API to include committed WAL data and refuses an existing
destination:

```bash
uv run --no-sync python -c "from pathlib import Path; import sqlite3; p=Path('data/news.db').resolve(); q=Path('data/news-before-migration.db'); assert p.is_file() and not q.exists(); s=sqlite3.connect(p.as_uri()+'?mode=ro', uri=True); d=sqlite3.connect(q); s.backup(d); d.close(); s.close()"
```

Adjust the source and destination for a custom database URL. Keep a private
copy of the backup outside the project's working directory or deployment host;
it contains application data and account/session hashes.

```bash
uv run --no-sync python -m news_scraper.cli db-status
uv run --no-sync python -m news_scraper.cli adopt-db
uv run --no-sync python -m news_scraper.cli migrate
```

Only the exact known five-table and seven-table legacy schema layouts are
supported for adoption. The command compares table structure, columns, types,
nullability, defaults, primary keys, foreign keys, unique and check constraints,
indexes and related schema objects against the corresponding immutable migration.
It checks for foreign-key violations before stamping. Existing application rows
are not modified by stamping. A partial or incompatible schema, unexpected
constraint or orphaned record is rejected for manual review; do not force a
stamp or remove data to bypass these checks. Back up and inspect a copy instead.

## Production deployment

After configuring the host and .env.production, stop the application and build
the new image. The data volume remains mounted even when the service is stopped:

```bash
docker compose --env-file .env.production stop
docker compose --env-file .env.production build
```

For an existing database, first make a backup in the volume and copy it to a
private location outside the host (the existing app container may be stopped):

```bash
docker compose --env-file .env.production run --rm --no-deps app python -c "from pathlib import Path; import sqlite3; p=Path('/app/data/news.db'); q=Path('/app/data/news-before-migration.db'); assert p.is_file() and not q.exists(); s=sqlite3.connect(p.as_uri()+'?mode=ro', uri=True); d=sqlite3.connect(q); s.backup(d); d.close(); s.close()"
docker compose --env-file .env.production cp app:/app/data/news-before-migration.db ../news-before-migration.db
```

For an exact unversioned legacy database only, run the adoption command:

```bash
docker compose --env-file .env.production run --rm --no-deps app python -m news_scraper.cli adopt-db
```

For both fresh and adopted/versioned databases, apply the migration while the
application is stopped, then start the services:

```bash
docker compose --env-file .env.production run --rm --no-deps app python -m news_scraper.cli migrate
docker compose --env-file .env.production run --rm --no-deps app python -m news_scraper.cli db-status
docker compose --env-file .env.production up -d
```

## Rollback and future schema changes

Alembic revisions include downgrade functions. Downgrading 0002 removes user
accounts and sessions; downgrading 0001 removes news tables. Do not run these
on any database containing data you want to retain. Test downgrades only on
disposable databases unless you explicitly accept the loss and have a verified
backup. Do not force-stamp an unknown schema.

For a failed production upgrade, stop writers, preserve the failed database,
restore the pre-upgrade backup into a new database file, check integrity and
revision, and use the matching application release. Do not overwrite the live
file or copy only the main SQLite file while active WAL writers exist.

Developers can use the Alembic configuration at the repository root:

```bash
uv run --no-sync alembic current
uv run --no-sync alembic check
uv run --no-sync alembic revision --autogenerate -m "describe schema change"
```

Use a disposable development database for generating a revision. Review the
generated operations and imports, including SQLModel-specific types, before
applying. Add explicit up/down tests; never edit already-deployed revisions.
The supported upgrade command is the application's guarded migrate command.
