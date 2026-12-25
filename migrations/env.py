"""Alembic environment: uses the app's database URL and schema."""
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from backend.core import schema

config = context.config
if config.config_file_name and config.attributes.get("configure_logging", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = schema.metadata


def include_object(obj, name, type_, reflected, compare_to):
    # Only used when generating the 0001 baseline from the current schema.
    if os.getenv("ALEMBIC_BASELINE_ONLY") == "1":
        if type_ == "table" and name in schema.PHASE6:
            return False
        if type_ == "column" and name == "customer_id" and obj.table.name == "orders":
            return False
        if type_ == "foreign_key_constraint" and obj.table.name == "orders" and "customer_id" in obj.column_keys:
            return False
    return True


def _url():
    from backend.core.database import database_url
    return config.attributes.get("url") or database_url()


def run_migrations_offline():
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True,
                      include_object=include_object, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    connection = config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        _run(connection)
    engine.dispose()


def _run(connection):
    # render_as_batch: SQLite can't ALTER most things, so Alembic rebuilds tables there.
    context.configure(connection=connection, target_metadata=target_metadata,
                      include_object=include_object, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
