"""Run Alembic migrations from the app (start-up) and from scripts."""
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.pool import NullPool

from backend.core import schema
from backend.core.config import BASE_DIR


def _config(url, connection=None):
    config = Config(str(BASE_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BASE_DIR / "migrations"))
    config.attributes.update(url=url, connection=connection, configure_logging=False)
    return config


def _url():
    from backend.core.database import database_url
    return database_url()


def existing_tables(conn):
    if conn.dialect == "sqlite":
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {r[0] for r in conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")}


def _run(action, *args):
    url = _url()
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.begin() as connection:
            action(_config(url, connection), *args)
    finally:
        engine.dispose()


def upgrade(revision="head"):
    _run(command.upgrade, revision)


def stamp(revision):
    _run(command.stamp, revision)


def create_fresh():
    """New, empty database: create every table from the schema, then mark it as up to date
    (Alembic's recommended way to start a new database)."""
    url = _url()
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.begin() as connection:
            schema.metadata.create_all(connection)
            command.stamp(_config(url, connection), "head")
    finally:
        engine.dispose()


def current_revision():
    url = _url()
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            if "alembic_version" not in inspect(connection).get_table_names():
                return None
            return connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
    finally:
        engine.dispose()


_HEAD = None


def head_revision():
    """The newest migration in migrations/versions (read once)."""
    global _HEAD
    if _HEAD is None:
        from alembic.script import ScriptDirectory
        _HEAD = ScriptDirectory.from_config(_config(_url())).get_current_head()
    return _HEAD
