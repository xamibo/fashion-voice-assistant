"""Database connections for SQLite (development, tests) and PostgreSQL (production).

The app's queries are plain SQL with "?" placeholders, written in the subset
both databases understand. This adapter:
- opens connections from a SQLAlchemy engine (pooled for PostgreSQL),
- converts "?" to the driver's placeholder,
- returns rows that work like sqlite3.Row (row["name"], row[0], dict(row)),
- gives inserts into tables with an integer id a working `lastrowid`
  (PostgreSQL has no lastrowid, so "RETURNING id" is added),
- and provides begin_write(): the single-writer lock that protects stock
  (BEGIN IMMEDIATE on SQLite, a transaction-scoped advisory lock on PostgreSQL).

Choose the database with DATABASE_URL, e.g.
    postgresql+psycopg://user:password@host:5432/fashion
Without it the SQLite file data/shop.db is used.
"""
import re
import threading

from sqlalchemy import create_engine, event
from sqlalchemy.pool import NullPool

from backend.core.schema import ID_TABLES

WRITE_LOCK_KEY = 4207   # any constant: all writers that need the lock share it

_engines = {}
_engines_lock = threading.Lock()
_INSERT_TABLE = re.compile(r"^\s*INSERT\s+INTO\s+(\w+)", re.IGNORECASE)


def engine_for(url: str):
    with _engines_lock:
        if url not in _engines:
            if url.startswith("sqlite"):
                # NullPool: open and close the file each time (no locked files on Windows).
                engine = create_engine(url, poolclass=NullPool)

                @event.listens_for(engine, "connect")
                def _sqlite_pragmas(dbapi_connection, _record):
                    dbapi_connection.execute("PRAGMA foreign_keys = ON")
            else:
                engine = create_engine(url, pool_size=5, max_overflow=10, pool_pre_ping=True,
                                       pool_recycle=1800)
            _engines[url] = engine
        return _engines[url]


def dispose_all():
    with _engines_lock:
        for engine in _engines.values():
            engine.dispose()
        _engines.clear()


class Row:
    """Like sqlite3.Row: index by position or column name; dict(row) works."""
    __slots__ = ("_keys", "_values", "_index")

    def __init__(self, keys, values, index):
        self._keys, self._values, self._index = keys, values, index

    def __getitem__(self, key):
        return self._values[self._index[key] if isinstance(key, str) else key]

    def keys(self):
        return list(self._keys)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __repr__(self):
        return f"Row({dict(zip(self._keys, self._values))})"


class Result:
    def __init__(self, cursor, lastrowid=None, rows=None):
        self._cursor = cursor
        self.rowcount = cursor.rowcount
        self.lastrowid = lastrowid
        self._rows = rows          # already fetched (INSERT ... RETURNING)
        if cursor.description:
            self._keys = tuple(d[0] for d in cursor.description)
            self._index = {k: i for i, k in enumerate(self._keys)}

    def _wrap(self, values):
        return Row(self._keys, tuple(values), self._index) if values is not None else None

    def fetchone(self):
        if self._rows is not None:
            return self._wrap(self._rows.pop(0)) if self._rows else None
        if not self._cursor.description:
            return None
        return self._wrap(self._cursor.fetchone())

    def fetchall(self):
        if self._rows is not None:
            rows, self._rows = self._rows, []
            return [self._wrap(r) for r in rows]
        if not self._cursor.description:
            return []
        return [self._wrap(r) for r in self._cursor.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class Connection:
    """One database connection. Use as a context manager: commits on success,
    rolls back on error, then closes (returns it to the pool)."""

    def __init__(self, engine):
        self.dialect = engine.dialect.name          # "sqlite" or "postgresql"
        self._raw = engine.raw_connection()

    # --- SQL translation -------------------------------------------------
    def _prepare(self, sql):
        if self.dialect == "postgresql":
            # psycopg uses %s placeholders, so literal % must be doubled first.
            sql = sql.replace("%", "%%").replace("?", "%s")
        return sql

    def execute(self, sql, params=()):
        cursor = self._raw.cursor()
        match = _INSERT_TABLE.match(sql)
        wants_id = bool(match) and match.group(1).lower() in ID_TABLES and "RETURNING" not in sql.upper()
        if wants_id and self.dialect == "postgresql":
            cursor.execute(self._prepare(sql.rstrip().rstrip(";") + " RETURNING id"), tuple(params))
            rows = cursor.fetchall()
            return Result(cursor, rows[0][0] if rows else None, rows=[])
        cursor.execute(self._prepare(sql), tuple(params))
        return Result(cursor, cursor.lastrowid if wants_id else None)

    def executemany(self, sql, seq_of_params):
        cursor = self._raw.cursor()
        cursor.executemany(self._prepare(sql), [tuple(p) for p in seq_of_params])
        return Result(cursor)

    def begin_write(self):
        """Take the write lock for a read-check-write sequence (e.g. stock checks).

        SQLite: BEGIN IMMEDIATE (one writer at a time).
        PostgreSQL: an advisory lock held until commit/rollback, so these
        sequences run one at a time across all app instances.
        """
        if self.dialect == "sqlite":
            self.execute("BEGIN IMMEDIATE")
        else:
            self.execute("SELECT pg_advisory_xact_lock(?)", (WRITE_LOCK_KEY,))

    def table_columns(self, table):
        if self.dialect == "sqlite":
            return {row["name"] for row in self.execute(f"PRAGMA table_info({table})")}
        rows = self.execute("SELECT column_name FROM information_schema.columns WHERE table_name=?", (table,))
        return {row[0] for row in rows}

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._raw.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()
        return False
