"""PostgreSQL connection pool module.

Provides a thread-safe singleton PooledDB instance for psycopg2 connections
with RealDictCursor (dict-like rows, equivalent to sqlite3.Row).

Usage:
    from .pg_pool import get_pg_conn, get_pg_conn_context, ensure_pg_tables

    conn = get_pg_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT ...", (param,))
        rows = cur.fetchall()
        conn.commit()
    finally:
        conn.close()  # returns to pool

    # Or use the context manager:
    with get_pg_conn_context() as conn:
        cur = conn.cursor()
        cur.execute("SELECT ...")
"""

import logging
import os
import threading
from contextlib import contextmanager

logger = logging.getLogger(__name__)

_pg_pool = None
_pg_pool_lock = threading.Lock()
PG_AVAILABLE = False

try:
    import psycopg2
    import psycopg2.extras
    from dbutils.pooled_db import PooledDB

    PG_AVAILABLE = True
except ImportError:
    logger.warning("psycopg2 or dbutils not installed; PostgreSQL features unavailable")


class _PgConnectionWrapper:
    """Wraps a psycopg2 connection to mimic sqlite3.Connection's API.

    This allows the existing codebase (which calls conn.execute(), conn.commit(),
    conn.rollback(), conn.close()) to work with psycopg2 with minimal changes.
    """

    def __init__(self, raw_conn):
        self._conn = raw_conn
        self._cursor = None

    def execute(self, sql, params=None):
        """Execute a SQL statement, returning a cursor with results.

        Mimics sqlite3.Connection.execute() — creates a new cursor per call
        and returns it so the caller can call .fetchone()/.fetchall() on it.
        """
        cur = self._conn.cursor()
        if params is not None:
            cur.execute(sql, params)
        else:
            cur.execute(sql)
        self._cursor = cur
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        """Return the underlying connection to the pool."""
        try:
            self._conn.close()
        except Exception:
            pass

    def cursor(self):
        return self._conn.cursor()

    @property
    def raw(self):
        return self._conn


def _resolve_pg_config():
    """Read PostgreSQL config from environment (works outside Flask app context)."""
    return {
        "host": os.getenv("PG_HOST", "localhost"),
        "port": int(os.getenv("PG_PORT", "5432")),
        "user": os.getenv("PG_USER", "postgres"),
        "password": os.getenv("PG_PASSWORD", ""),
        "database": os.getenv("PG_DB", "ragcrawler"),
        "maxconnections": int(os.getenv("PG_POOL_SIZE", "10")),
    }


def _get_pg_pool():
    """Lazy-initialize the PostgreSQL connection pool (double-checked locking)."""
    global _pg_pool
    if _pg_pool is not None:
        return _pg_pool

    if not PG_AVAILABLE:
        raise RuntimeError("psycopg2 / dbutils is not installed; cannot create PostgreSQL pool")

    with _pg_pool_lock:
        if _pg_pool is not None:
            return _pg_pool

        cfg = _resolve_pg_config()
        logger.info(
            "Initializing PostgreSQL pool: host=%s port=%s db=%s user=%s max=%s",
            cfg["host"],
            cfg["port"],
            cfg["database"],
            cfg["user"],
            cfg["maxconnections"],
        )
        _pg_pool = PooledDB(
            creator=psycopg2,
            maxconnections=cfg["maxconnections"],
            mincached=2,
            maxcached=5,
            blocking=True,
            host=cfg["host"],
            port=cfg["port"],
            user=cfg["user"],
            password=cfg["password"],
            database=cfg["database"],
            cursor_factory=psycopg2.extras.RealDictCursor,
        )
        return _pg_pool


def get_pg_conn():
    """Return a wrapped PostgreSQL connection from the pool.

    Returns a _PgConnectionWrapper that mimics sqlite3.Connection:
      - .execute(sql, params) → returns cursor (call .fetchone()/.fetchall())
      - .commit() / .rollback() / .close()

    Uses RealDictCursor internally so rows are dict-like (row['col'] access).
    """
    pool = _get_pg_pool()
    raw_conn = pool.connection()
    # Ensure tables exist on first connection
    ensure_pg_tables(raw_conn)
    return _PgConnectionWrapper(raw_conn)


@contextmanager
def get_pg_conn_context():
    """Context manager that yields a PostgreSQL connection.

    Commits on success, rolls back on exception, returns to pool on exit.
    Semantics match database.py's original get_db_connection().
    """
    conn = get_pg_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── Table DDL ──────────────────────────────────────────────────────────────

_CHAT_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS chat_messages (
    id BIGSERIAL PRIMARY KEY,
    chat_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    ts_ms BIGINT NOT NULL,
    references_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_chat_id_id
    ON chat_messages(chat_id, id);

CREATE TABLE IF NOT EXISTS chat_sessions (
    chat_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    updated_at_ms BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    description TEXT DEFAULT '',
    dataset_ids TEXT DEFAULT '[]',
    create_time_ms BIGINT NOT NULL,
    prompt_json TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_chats_create_time_ms
    ON chats(create_time_ms DESC);
"""

_KEYWORD_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS keyword_sessions (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL DEFAULT '',
    ts TEXT NOT NULL,
    count INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_sessions_source ON keyword_sessions(source);
CREATE INDEX IF NOT EXISTS idx_sessions_ts ON keyword_sessions(ts);

CREATE TABLE IF NOT EXISTS session_keywords (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL,
    keyword TEXT NOT NULL,
    sort_order INTEGER DEFAULT 0,
    FOREIGN KEY (session_id) REFERENCES keyword_sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_session_keywords_session
    ON session_keywords(session_id);

CREATE TABLE IF NOT EXISTS keyword_combinations (
    id BIGSERIAL PRIMARY KEY,
    keyword TEXT NOT NULL,
    source TEXT DEFAULT '',
    ts TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_combinations_source
    ON keyword_combinations(source);

CREATE TABLE IF NOT EXISTS extraction_history (
    id BIGSERIAL PRIMARY KEY,
    domain TEXT NOT NULL DEFAULT '',
    keyword TEXT NOT NULL,
    ts TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_extraction_domain
    ON extraction_history(domain);
"""

_TABLES_INITIALIZED = False
_TABLES_LOCK = threading.Lock()


def ensure_pg_tables(conn=None):
    """Idempotent table creation for all chat + keyword tables.

    Safe to call multiple times — uses CREATE TABLE IF NOT EXISTS.
    If conn is provided, uses it; otherwise gets one from the pool.
    """
    global _TABLES_INITIALIZED
    if _TABLES_INITIALIZED:
        return

    if not PG_AVAILABLE:
        return

    with _TABLES_LOCK:
        if _TABLES_INITIALIZED:
            return

        should_close = conn is None
        if conn is None:
            try:
                pool = _get_pg_pool()
                conn = pool.connection()
            except Exception:
                logger.warning("Cannot create PG pool yet; skipping table init")
                return

        try:
            cur = conn.cursor()
            for statement in (_CHAT_TABLES_SQL + _KEYWORD_TABLES_SQL).split(";"):
                stmt = statement.strip()
                if stmt:
                    cur.execute(stmt)
            conn.commit()
            _TABLES_INITIALIZED = True
            logger.info("PostgreSQL tables initialized successfully")
        except Exception:
            conn.rollback()
            logger.exception("Failed to initialize PostgreSQL tables")
            raise
        finally:
            if should_close:
                conn.close()
