"""Copy all shop data from the SQLite database to an empty PostgreSQL database.

Usage (PowerShell):
    $env:DATABASE_URL = "postgresql+psycopg://user:password@host:5432/fashion"
    python scripts/migrate_sqlite_to_postgres.py                 # reads data/shop.db
    python scripts/migrate_sqlite_to_postgres.py path\\to\\shop.db

Steps: upgrade the SQLite file to the latest schema, create the schema in PostgreSQL,
copy every table in foreign-key order inside one transaction, move the id sequences
past the copied ids, then compare row counts. Refuses to run if PostgreSQL already
has shop data, so it can't mix two shops.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, func, insert, select, text  # noqa: E402

from backend.core import database, migrate, schema  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sqlite_file", nargs="?", default=str(database.DB_PATH))
    args = parser.parse_args()

    target_url = database.database_url()
    if not target_url.startswith("postgresql"):
        sys.exit("Set DATABASE_URL to the PostgreSQL database to copy into.")
    source_file = Path(args.sqlite_file).resolve()
    if not source_file.exists():
        sys.exit(f"SQLite file not found: {source_file}")
    source_url = f"sqlite:///{source_file.as_posix()}"

    # 1. Bring the SQLite file to the latest schema (same steps as an app start).
    original = database.database_url
    database.database_url = lambda: source_url
    database.DB_PATH = source_file
    try:
        database.initialize_database()
    finally:
        database.database_url = original

    target = create_engine(target_url)
    with target.connect() as conn:
        existing = set(conn.execute(text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")).scalars())
        if "products" in existing and conn.execute(text("SELECT COUNT(*) FROM products")).scalar():
            sys.exit("PostgreSQL already has products. Use an empty database.")
    # 2. Schema in PostgreSQL (empty tables, stamped with the latest migration).
    if "alembic_version" not in existing:
        migrate.create_fresh()
    else:
        migrate.upgrade()

    source = create_engine(source_url)
    counts = {}
    with source.connect() as src, target.begin() as dst:
        for table in schema.metadata.sorted_tables:          # parents before children
            rows = [dict(r._mapping) for r in src.execute(select(table))]
            if rows:
                dst.execute(insert(table), rows)
            counts[table.name] = len(rows)
            # Next new id continues after the copied ones.
            if "id" in table.c and table.c.id.autoincrement and rows:
                dst.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                    f"(SELECT MAX(id) FROM {table.name}))"))
    # 3. Verify.
    problems = []
    with target.connect() as conn:
        for table in schema.metadata.sorted_tables:
            copied = conn.execute(select(func.count()).select_from(table)).scalar()
            if copied != counts[table.name]:
                problems.append(f"{table.name}: {counts[table.name]} in SQLite, {copied} in PostgreSQL")
    source.dispose()
    target.dispose()
    for name, n in counts.items():
        if n:
            print(f"  {name}: {n}")
    if problems:
        sys.exit("Row counts differ:\n  " + "\n  ".join(problems))
    print(f"Copied {sum(counts.values())} rows from {source_file.name}. Row counts match.")


if __name__ == "__main__":
    main()
