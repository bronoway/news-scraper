"""Alembic environment using the application's database configuration."""
from alembic import context
from sqlmodel import SQLModel

from news_scraper.db import models  # noqa: F401
from news_scraper.db.session import get_engine
from news_scraper.settings import get_settings


def migrate(connection):
    context.configure(connection=connection, target_metadata=SQLModel.metadata,
                      compare_type=True, compare_server_default=True,
                      render_as_batch=connection.dialect.name == "sqlite")
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=get_settings().database_url, target_metadata=SQLModel.metadata,
                      literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()
else:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        migrate(connection)
    else:
        engine = get_engine(get_settings().database_url)
        try:
            with engine.begin() as connection:
                if connection.dialect.name == "sqlite":
                    connection.exec_driver_sql("BEGIN IMMEDIATE")
                migrate(connection)
        finally:
            engine.dispose()
