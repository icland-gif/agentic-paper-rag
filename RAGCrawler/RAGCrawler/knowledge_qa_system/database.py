"""Database module for keyword data — now backed by PostgreSQL.

Uses the shared pg_pool connection pool. The original SQLite code is replaced
but the public API (get_db_connection, init_db, row_to_dict, row_to_dicts)
remains backward-compatible.
"""

import os
from contextlib import contextmanager

try:
    from .pg_pool import get_pg_conn_context, ensure_pg_tables
except ImportError:
    from pg_pool import get_pg_conn_context, ensure_pg_tables

# Kept for backward compatibility with code that references this path
DATABASE_PATH = os.path.join(os.path.dirname(__file__), 'data', 'keywords.db')


def get_db_path():
    """Deprecated — kept for backward compatibility. Returns the old path."""
    os.makedirs(os.path.dirname(DATABASE_PATH), exist_ok=True)
    return DATABASE_PATH


@contextmanager
def get_db_connection():
    """Context manager yielding a PostgreSQL connection via the shared pool.

    Commits on success, rolls back on exception, returns connection to pool.
    Rows are RealDictCursor dicts — access via row['column'] or dict(row).
    """
    with get_pg_conn_context() as conn:
        yield conn


def init_db():
    """Ensure all keyword tables exist (idempotent)."""
    ensure_pg_tables()


def row_to_dict(row):
    """Convert a database row to a plain dict (pass-through for RealDictCursor)."""
    if row is None:
        return None
    return dict(row)


def row_to_dicts(rows):
    """Convert a list of database rows to plain dicts."""
    return [dict(row) for row in rows]
