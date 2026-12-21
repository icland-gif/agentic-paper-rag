import pytest
import os
import sys
import tempfile
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import (
    init_db,
    get_db_connection,
    row_to_dict,
    row_to_dicts
)

class TestDatabase:
    def test_init_db_creates_tables(self, temp_dir, monkeypatch):
        db_path = os.path.join(temp_dir, 'test.db')

        def mock_get_db_path():
            return db_path

        monkeypatch.setattr('database.DATABASE_PATH', db_path)

        init_db()

        assert os.path.exists(db_path)

        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()

        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [row[0] for row in cursor.fetchall()]

        assert 'keyword_sessions' in tables
        assert 'session_keywords' in tables
        assert 'keyword_combinations' in tables
        assert 'extraction_history' in tables

        conn.close()

    def test_row_to_dict_none(self):
        result = row_to_dict(None)
        assert result is None

    def test_row_to_dict_with_data(self):
        mock_row = sqlite3.Row({'id': 1, 'name': 'test'})
        result = row_to_dict(mock_row)

        assert isinstance(result, dict)
        assert result['id'] == 1
        assert result['name'] == 'test'

    def test_row_to_dicts(self):
        mock_rows = [
            sqlite3.Row({'id': 1, 'name': 'test1'}),
            sqlite3.Row({'id': 2, 'name': 'test2'}),
        ]

        result = row_to_dicts(mock_rows)

        assert isinstance(result, list)
        assert len(result) == 2
        assert result[0]['id'] == 1
        assert result[1]['id'] == 2

    def test_row_to_dicts_empty(self):
        result = row_to_dicts([])
        assert result == []

    def test_get_db_connection(self, temp_dir, monkeypatch):
        db_path = os.path.join(temp_dir, 'test.db')
        monkeypatch.setattr('database.DATABASE_PATH', db_path)

        init_db()

        with get_db_connection() as conn:
            assert conn is not None
            cursor = conn.cursor()
            cursor.execute('SELECT COUNT(*) FROM keyword_sessions')
            count = cursor.fetchone()[0]
            assert count == 0

    def test_session_crud_operations(self, temp_dir, monkeypatch):
        db_path = os.path.join(temp_dir, 'test.db')
        monkeypatch.setattr('database.DATABASE_PATH', db_path)

        init_db()

        with get_db_connection() as conn:
            cursor = conn.cursor()

            cursor.execute('''
                INSERT INTO keyword_sessions (id, source, ts, count)
                VALUES (?, ?, ?, ?)
            ''', ('test-session-1', 'Test Source', '2025-01-01T10:00:00', 5))

            cursor.execute('SELECT * FROM keyword_sessions WHERE id = ?', ('test-session-1',))
            row = cursor.fetchone()

            assert row is not None
            assert row['source'] == 'Test Source'
            assert row['count'] == 5

            cursor.execute('''
                UPDATE keyword_sessions SET count = 10 WHERE id = ?
            ''', ('test-session-1',))

            cursor.execute('SELECT count FROM keyword_sessions WHERE id = ?', ('test-session-1',))
            row = cursor.fetchone()
            assert row['count'] == 10

            cursor.execute('DELETE FROM keyword_sessions WHERE id = ?', ('test-session-1',))

            cursor.execute('SELECT * FROM keyword_sessions WHERE id = ?', ('test-session-1',))
            assert cursor.fetchone() is None

    def test_session_keywords_crud(self, temp_dir, monkeypatch):
        db_path = os.path.join(temp_dir, 'test.db')
        monkeypatch.setattr('database.DATABASE_PATH', db_path)

        init_db()

        with get_db_connection() as conn:
            cursor = conn.cursor()

            cursor.execute('''
                INSERT INTO keyword_sessions (id, source, ts, count)
                VALUES (?, ?, ?, ?)
            ''', ('test-session-2', 'Test Source', '2025-01-01T10:00:00', 3))

            keywords = ['keyword1', 'keyword2', 'keyword3']
            for idx, kw in enumerate(keywords):
                cursor.execute('''
                    INSERT INTO session_keywords (session_id, keyword, sort_order)
                    VALUES (?, ?, ?)
                ''', ('test-session-2', kw, idx))

            cursor.execute('''
                SELECT keyword FROM session_keywords
                WHERE session_id = ? ORDER BY sort_order
            ''', ('test-session-2',))
            result = [row['keyword'] for row in cursor.fetchall()]

            assert result == keywords

    def test_combinations_crud(self, temp_dir, monkeypatch):
        db_path = os.path.join(temp_dir, 'test.db')
        monkeypatch.setattr('database.DATABASE_PATH', db_path)

        init_db()

        with get_db_connection() as conn:
            cursor = conn.cursor()

            cursor.execute('''
                INSERT INTO keyword_combinations (keyword, source, ts)
                VALUES (?, ?, ?)
            ''', ('test OR example', 'test', '2025-01-01T10:00:00'))

            cursor.execute('SELECT * FROM keyword_combinations')
            rows = cursor.fetchall()

            assert len(rows) >= 1

    def test_extraction_history_crud(self, temp_dir, monkeypatch):
        db_path = os.path.join(temp_dir, 'test.db')
        monkeypatch.setattr('database.DATABASE_PATH', db_path)

        init_db()

        with get_db_connection() as conn:
            cursor = conn.cursor()

            cursor.execute('''
                INSERT INTO extraction_history (domain, keyword, ts)
                VALUES (?, ?, ?)
            ''', ('Test Domain', 'test-keyword', '2025-01-01T10:00:00'))

            cursor.execute('SELECT * FROM extraction_history WHERE domain = ?', ('Test Domain',))
            row = cursor.fetchone()

            assert row is not None
            assert row['keyword'] == 'test-keyword'
