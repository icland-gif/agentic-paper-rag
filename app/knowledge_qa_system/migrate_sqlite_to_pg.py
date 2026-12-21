"""Migrate data from SQLite databases to PostgreSQL.

Usage:
    python migrate_sqlite_to_pg.py [--dry-run] [--force]

Options:
    --dry-run   Validate and print counts, do not write to PostgreSQL.
    --force     Clear existing PostgreSQL tables before migration.
"""

import argparse
import json
import os
import sqlite3
import sys

# Ensure the knowledge_qa_system package is importable
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pg_pool import ensure_pg_tables, _resolve_pg_config, PG_AVAILABLE


def _get_psycopg2_conn():
    """Get a direct psycopg2 connection (bypasses the pool)."""
    if not PG_AVAILABLE:
        print("ERROR: psycopg2 is not installed. Run: pip install psycopg2-binary")
        sys.exit(1)

    import psycopg2
    import psycopg2.extras

    cfg = _resolve_pg_config()
    return psycopg2.connect(
        host=cfg["host"],
        port=cfg["port"],
        user=cfg["user"],
        password=cfg["password"],
        database=cfg["database"],
        cursor_factory=psycopg2.extras.RealDictCursor,
    )


def migrate_chat_history(sqlite_path: str, dry_run: bool, force: bool):
    """Migrate chat_history.db → PostgreSQL."""
    if not os.path.exists(sqlite_path):
        print(f"  [SKIP] Chat DB not found: {sqlite_path}")
        return

    sqlite_conn = sqlite3.connect(sqlite_path)
    sqlite_conn.row_factory = sqlite3.Row

    # Read from SQLite
    messages = sqlite_conn.execute(
        "SELECT chat_id, role, content, ts_ms, references_json FROM chat_messages ORDER BY id ASC"
    ).fetchall()
    sessions = sqlite_conn.execute(
        "SELECT chat_id, session_id, updated_at_ms FROM chat_sessions"
    ).fetchall()
    sqlite_conn.close()

    print(f"  chat_messages: {len(messages)} rows")
    print(f"  chat_sessions:  {len(sessions)} rows")

    if dry_run:
        return

    pg_conn = _get_psycopg2_conn()
    try:
        cur = pg_conn.cursor()

        if force:
            cur.execute("DELETE FROM chat_messages")
            cur.execute("DELETE FROM chat_sessions")

        if messages:
            from psycopg2.extras import execute_values

            rows = [
                (r["chat_id"], r["role"], r["content"], r["ts_ms"], r["references_json"])
                for r in messages
            ]
            execute_values(
                cur,
                "INSERT INTO chat_messages(chat_id, role, content, ts_ms, references_json) VALUES %s",
                rows,
            )
            # Reset the sequence
            cur.execute("SELECT MAX(id) FROM chat_messages")
            max_id = cur.fetchone()["max"]
            if max_id:
                cur.execute(
                    "SELECT setval('chat_messages_id_seq', %s)", (max_id,)
                )

        if sessions:
            from psycopg2.extras import execute_values

            rows = [(r["chat_id"], r["session_id"], r["updated_at_ms"]) for r in sessions]
            execute_values(
                cur,
                "INSERT INTO chat_sessions(chat_id, session_id, updated_at_ms) VALUES %s "
                "ON CONFLICT(chat_id) DO UPDATE SET session_id=excluded.session_id, "
                "updated_at_ms=excluded.updated_at_ms",
                rows,
            )

        pg_conn.commit()
        print("  [OK] Chat history migrated to PostgreSQL")
    except Exception as err:
        pg_conn.rollback()
        print(f"  [ERROR] Chat history migration failed: {err}")
        raise
    finally:
        pg_conn.close()


def migrate_keywords(sqlite_path: str, dry_run: bool, force: bool):
    """Migrate keywords.db → PostgreSQL."""
    if not os.path.exists(sqlite_path):
        print(f"  [SKIP] Keywords DB not found: {sqlite_path}")
        return

    sqlite_conn = sqlite3.connect(sqlite_path)
    sqlite_conn.row_factory = sqlite3.Row

    sessions = sqlite_conn.execute(
        "SELECT id, source, ts, count, created_at, updated_at FROM keyword_sessions"
    ).fetchall()
    session_kws = sqlite_conn.execute(
        "SELECT id, session_id, keyword, sort_order FROM session_keywords ORDER BY id ASC"
    ).fetchall()
    combinations = sqlite_conn.execute(
        "SELECT id, keyword, source, ts, created_at FROM keyword_combinations ORDER BY id ASC"
    ).fetchall()
    extractions = sqlite_conn.execute(
        "SELECT id, domain, keyword, ts, created_at FROM extraction_history ORDER BY id ASC"
    ).fetchall()
    sqlite_conn.close()

    print(f"  keyword_sessions:      {len(sessions)} rows")
    print(f"  session_keywords:      {len(session_kws)} rows")
    print(f"  keyword_combinations:  {len(combinations)} rows")
    print(f"  extraction_history:    {len(extractions)} rows")

    if dry_run:
        return

    pg_conn = _get_psycopg2_conn()
    try:
        cur = pg_conn.cursor()

        if force:
            cur.execute("DELETE FROM extraction_history")
            cur.execute("DELETE FROM keyword_combinations")
            cur.execute("DELETE FROM session_keywords")
            cur.execute("DELETE FROM keyword_sessions")

        from psycopg2.extras import execute_values

        if sessions:
            rows = [(r["id"], r["source"], r["ts"], r["count"], r["created_at"], r["updated_at"]) for r in sessions]
            execute_values(
                cur,
                "INSERT INTO keyword_sessions(id, source, ts, count, created_at, updated_at) VALUES %s "
                "ON CONFLICT(id) DO UPDATE SET source=excluded.source, ts=excluded.ts, "
                "count=excluded.count, updated_at=excluded.updated_at",
                rows,
            )

        if session_kws:
            rows = [(r["id"], r["session_id"], r["keyword"], r["sort_order"]) for r in session_kws]
            execute_values(
                cur,
                "INSERT INTO session_keywords(id, session_id, keyword, sort_order) VALUES %s "
                "ON CONFLICT DO NOTHING",
                rows,
            )
            cur.execute("SELECT MAX(id) FROM session_keywords")
            max_id = cur.fetchone()["max"]
            if max_id:
                cur.execute("SELECT setval('session_keywords_id_seq', %s)", (max_id,))

        if combinations:
            rows = [(r["id"], r["keyword"], r["source"], r["ts"], r["created_at"]) for r in combinations]
            execute_values(
                cur,
                "INSERT INTO keyword_combinations(id, keyword, source, ts, created_at) VALUES %s "
                "ON CONFLICT DO NOTHING",
                rows,
            )
            cur.execute("SELECT MAX(id) FROM keyword_combinations")
            max_id = cur.fetchone()["max"]
            if max_id:
                cur.execute("SELECT setval('keyword_combinations_id_seq', %s)", (max_id,))

        if extractions:
            rows = [(r["id"], r["domain"], r["keyword"], r["ts"], r["created_at"]) for r in extractions]
            execute_values(
                cur,
                "INSERT INTO extraction_history(id, domain, keyword, ts, created_at) VALUES %s "
                "ON CONFLICT DO NOTHING",
                rows,
            )
            cur.execute("SELECT MAX(id) FROM extraction_history")
            max_id = cur.fetchone()["max"]
            if max_id:
                cur.execute("SELECT setval('extraction_history_id_seq', %s)", (max_id,))

        pg_conn.commit()
        print("  [OK] Keywords data migrated to PostgreSQL")
    except Exception as err:
        pg_conn.rollback()
        print(f"  [ERROR] Keywords migration failed: {err}")
        raise
    finally:
        pg_conn.close()


def main():
    parser = argparse.ArgumentParser(description="Migrate SQLite data to PostgreSQL")
    parser.add_argument("--dry-run", action="store_true", help="Validate without writing")
    parser.add_argument("--force", action="store_true", help="Clear existing PG tables first")
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    chat_db = os.path.join(base_dir, "data", "chat_history.db")
    keywords_db = os.path.join(base_dir, "data", "keywords.db")

    print("=" * 60)
    print("SQLite → PostgreSQL Migration")
    print("=" * 60)
    if args.dry_run:
        print("MODE: DRY RUN (no writes)")
    if args.force:
        print("MODE: FORCE (will clear existing PG tables)")

    # Ensure tables exist
    if not args.dry_run:
        print("\nEnsuring PostgreSQL tables exist...")
        ensure_pg_tables()
        print("  [OK] Tables ready")

    print("\n--- Chat History ---")
    migrate_chat_history(chat_db, args.dry_run, args.force)

    print("\n--- Keywords ---")
    migrate_keywords(keywords_db, args.dry_run, args.force)

    print("\n" + "=" * 60)
    print("Migration complete!" if not args.dry_run else "Dry run complete (no data written).")
    print("=" * 60)


if __name__ == "__main__":
    main()
