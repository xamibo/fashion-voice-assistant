"""Run the database-backed test classes again on PostgreSQL.

Skipped unless TEST_POSTGRES_URL is set, e.g. (docker compose / CI):
    TEST_POSTGRES_URL=postgresql+psycopg://postgres:testpass@127.0.0.1:55432/fashion_test

Every test starts from an empty schema, created through the app's normal start-up
(initialize_database -> create tables -> stamp the latest Alembic migration).
Tests that upgrade old SQLite files are SQLite-only and left out here.
"""
import importlib
import inspect
import os
import unittest
from unittest.mock import patch

PG_URL = os.getenv("TEST_POSTGRES_URL", "").strip()
MODULES = ["test_agent", "test_payments", "test_analytics", "test_whatsapp", "test_regressions",
           "test_vector_store", "test_accounts", "test_security"]
SQLITE_ONLY = {"MigrationTests", "test_old_cart_table_is_migrated", "RealModelTests"}


def reset_schema():
    from backend.core import db
    from sqlalchemy import create_engine, text
    db.dispose_all()                      # pooled connections may hold plans for dropped tables
    engine = create_engine(PG_URL)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()


class PostgresMixin:
    def setUp(self):
        self._pg_patch = patch("backend.core.database.database_url", return_value=PG_URL)
        self._pg_patch.start()
        reset_schema()
        super().setUp()

    def tearDown(self):
        try:
            super().tearDown()
        finally:
            self._pg_patch.stop()
            from backend.core import db
            db.dispose_all()


def _import(name):
    try:
        return importlib.import_module(name)                  # python -m unittest discover -s tests
    except ImportError:
        return importlib.import_module(f"tests.{name}")       # python -m unittest tests.test_postgres


def load_tests(loader, standard_tests, pattern):
    suite = unittest.TestSuite()
    if not PG_URL:
        suite.addTest(unittest.FunctionTestCase(
            lambda: (_ for _ in ()).throw(unittest.SkipTest("Set TEST_POSTGRES_URL to run the PostgreSQL tests")),
            description="PostgreSQL tests"))
        return suite
    for module_name in MODULES:
        try:
            module = _import(module_name)
        except ImportError:
            continue
        for name, cls in vars(module).items():
            if not (inspect.isclass(cls) and issubclass(cls, unittest.TestCase)
                    and cls.__module__ == module.__name__ and name not in SQLITE_ONLY):
                continue
            pg_cls = type(f"Postgres{name}", (PostgresMixin, cls), {"__module__": __name__})
            for test_name in loader.getTestCaseNames(pg_cls):
                if test_name not in SQLITE_ONLY:
                    suite.addTest(pg_cls(test_name))
    return suite
