import os
import sys
import json
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database import get_db_path, init_db, get_db_connection

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
RECORDS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'records.jsonl')
COMBINATIONS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'combinations.jsonl')
EXTRACTION_HISTORY_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'extraction_history.jsonl')
SESSIONS_DIR = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'sessions')

def slug(text: str):
    s = (text or '').strip()
    if not s:
        return 'unknown'
    invalid = '<>:"|?*'
    for ch in invalid:
        s = s.replace(ch, '_')
    return s[:30]

def migrate_from_records():
    if not os.path.exists(RECORDS_FILE_PATH):
        print(f"记录文件不存在: {RECORDS_FILE_PATH}")
        return 0

    count = 0
    with get_db_connection() as conn:
        cursor = conn.cursor()
        with open(RECORDS_FILE_PATH, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    source = obj.get('source', '')
                    ts = obj.get('ts', '')
                    keywords = obj.get('keywords', [])
                    if isinstance(keywords, list):
                        count_kw = len(keywords)
                    else:
                        count_kw = obj.get('count', 0)

                    session_id = f"{ts.replace(':', '-').replace('.', '-')}-{slug(source)}"

                    cursor.execute('''
                        INSERT OR REPLACE INTO keyword_sessions (id, source, ts, count)
                        VALUES (?, ?, ?, ?)
                    ''', (session_id, source, ts, count_kw))

                    cursor.execute('DELETE FROM session_keywords WHERE session_id = ?', (session_id,))
                    for idx, kw in enumerate(keywords):
                        if isinstance(keywords, list):
                            cursor.execute('''
                                INSERT INTO session_keywords (session_id, keyword, sort_order)
                                VALUES (?, ?, ?)
                            ''', (session_id, str(kw), idx))

                    count += 1
                except Exception as e:
                    print(f"处理记录出错: {e}")
                    continue

    print(f"迁移了 {count} 条记录")
    return count

def migrate_from_combinations():
    if not os.path.exists(COMBINATIONS_FILE_PATH):
        print(f"组合文件不存在: {COMBINATIONS_FILE_PATH}")
        return 0

    count = 0
    with get_db_connection() as conn:
        cursor = conn.cursor()
        with open(COMBINATIONS_FILE_PATH, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    keyword = obj.get('keyword', '')
                    source = obj.get('source', '')
                    ts = obj.get('ts', '')

                    if keyword:
                        cursor.execute('''
                            INSERT INTO keyword_combinations (keyword, source, ts)
                            VALUES (?, ?, ?)
                        ''', (keyword, source, ts))
                        count += 1
                except Exception as e:
                    print(f"处理组合出错: {e}")
                    continue

    print(f"迁移了 {count} 条组合")
    return count

def migrate_from_sessions():
    if not os.path.exists(SESSIONS_DIR):
        print(f"Sessions目录不存在: {SESSIONS_DIR}")
        return 0

    count = 0
    with get_db_connection() as conn:
        cursor = conn.cursor()
        for name in os.listdir(SESSIONS_DIR):
            folder = os.path.join(SESSIONS_DIR, name)
            if not os.path.isdir(folder):
                continue

            p_meta = os.path.join(folder, 'meta.json')
            p_txt = os.path.join(folder, 'keywords.txt')

            meta = {}
            try:
                if os.path.exists(p_meta):
                    with open(p_meta, 'r', encoding='utf-8') as f:
                        meta = json.load(f)
            except Exception:
                meta = {}

            kws = []
            try:
                if os.path.exists(p_txt):
                    with open(p_txt, 'r', encoding='utf-8') as f:
                        kws = [line.strip() for line in f if line.strip()]
            except Exception:
                kws = []

            if not meta and not kws:
                continue

            session_id = name
            source = meta.get('source', '')
            ts = meta.get('ts', '')

            cursor.execute('SELECT id FROM keyword_sessions WHERE id = ?', (session_id,))
            if cursor.fetchone():
                continue

            cursor.execute('''
                INSERT INTO keyword_sessions (id, source, ts, count)
                VALUES (?, ?, ?, ?)
            ''', (session_id, source, ts, len(kws)))

            for idx, kw in enumerate(kws):
                cursor.execute('''
                    INSERT INTO session_keywords (session_id, keyword, sort_order)
                    VALUES (?, ?, ?)
                ''', (session_id, kw, idx))

            count += 1

    print(f"从sessions目录迁移了 {count} 条会话")
    return count

def migrate_all():
    print("开始数据库迁移...")

    os.makedirs(os.path.dirname(get_db_path()), exist_ok=True)
    init_db()
    print("数据库表初始化完成")

    print("\n=== 迁移 records.jsonl ===")
    migrate_from_records()

    print("\n=== 迁移 combinations.jsonl ===")
    migrate_from_combinations()

    print("\n=== 迁移 sessions 目录 ===")
    migrate_from_sessions()

    print("\n数据库迁移完成!")

    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM keyword_sessions')
        print(f"会话总数: {cursor.fetchone()[0]}")

        cursor.execute('SELECT COUNT(*) FROM session_keywords')
        print(f"关键词总数: {cursor.fetchone()[0]}")

        cursor.execute('SELECT COUNT(*) FROM keyword_combinations')
        print(f"组合总数: {cursor.fetchone()[0]}")

if __name__ == '__main__':
    migrate_all()
