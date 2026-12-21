import os
import json
import shutil
from .database import get_db_connection, row_to_dict, row_to_dicts

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RECORDS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'records.jsonl')
COMBINATIONS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'combinations.jsonl')
SESSIONS_DIR = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'sessions')

def _ensure_file():
    os.makedirs(os.path.dirname(RECORDS_FILE_PATH), exist_ok=True)
    if not os.path.exists(RECORDS_FILE_PATH):
        with open(RECORDS_FILE_PATH, 'w', encoding='utf-8') as f:
            f.write('')
    if not os.path.exists(COMBINATIONS_FILE_PATH):
        with open(COMBINATIONS_FILE_PATH, 'w', encoding='utf-8') as f:
            f.write('')
    os.makedirs(SESSIONS_DIR, exist_ok=True)

def _slug(text: str):
    s = (text or '').strip()
    if not s:
        return 'unknown'
    invalid = '<>:"/\\|?*'
    for ch in invalid:
        s = s.replace(ch, '_')
    return s[:30]

def load_keywords():
    KEYWORDS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'keywords.txt')
    _ensure_file()
    kws = []
    try:
        with open(KEYWORDS_FILE_PATH, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                parts = [p.strip() for p in re_split(line) if p.strip()]
                if parts:
                    kws.extend(parts)
    except Exception:
        pass
    seen = set()
    unique = []
    for k in kws:
        if k not in seen:
            seen.add(k)
            unique.append(k)
    return unique

def re_split(text: str):
    import re
    return re.split(r'[，,;\n]+', text)

def load_sessions(page: int = 1, page_size: int = 8):
    _ensure_file()
    with get_db_connection() as conn:
        cursor = conn.cursor()

        cursor.execute('SELECT COUNT(*) FROM keyword_sessions')
        total = cursor.fetchone()[0]

        offset = (page - 1) * page_size
        cursor.execute('''
            SELECT id, source, ts, count
            FROM keyword_sessions
            ORDER BY ts DESC
            LIMIT ? OFFSET ?
        ''', (page_size, offset))
        rows = cursor.fetchall()

        items = []
        for row in rows:
            session_id = row['id']
            cursor.execute('SELECT keyword FROM session_keywords WHERE session_id = ? ORDER BY sort_order', (session_id,))
            keywords = [r['keyword'] for r in cursor.fetchall()]
            items.append({
                'id': session_id,
                'source': row['source'],
                'ts': row['ts'],
                'keywords': keywords
            })

        total_pages = (total + page_size - 1) // page_size if total > 0 else 1

        return {
            'items': items,
            'total': total,
            'page': page,
            'page_size': page_size,
            'total_pages': total_pages
        }

def load_all_sessions():
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT id, source, ts, count FROM keyword_sessions ORDER BY ts DESC')
        rows = cursor.fetchall()

        items = []
        for row in rows:
            session_id = row['id']
            cursor.execute('SELECT keyword FROM session_keywords WHERE session_id = ? ORDER BY sort_order', (session_id,))
            keywords = [r['keyword'] for r in cursor.fetchall()]
            items.append({
                'id': session_id,
                'source': row['source'],
                'ts': row['ts'],
                'keywords': keywords
            })

        return items

def save_session(source: str, keywords: list, ts: str):
    _ensure_file()
    name = ts.replace(':', '-').replace('.', '-')
    folder = os.path.join(SESSIONS_DIR, name + '-' + _slug(source))
    os.makedirs(folder, exist_ok=True)
    p_txt = os.path.join(folder, 'keywords.txt')
    p_meta = os.path.join(folder, 'meta.json')
    try:
        with open(p_txt, 'w', encoding='utf-8') as f:
            f.write('\n'.join(keywords))
    except Exception:
        pass
    try:
        with open(p_meta, 'w', encoding='utf-8') as f:
            f.write(json.dumps({'source': source, 'ts': ts, 'count': len(keywords)}, ensure_ascii=False))
    except Exception:
        pass

def add_session_to_db(session_id: str, source: str, keywords: list, ts: str):
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO keyword_sessions (id, source, ts, count)
            VALUES (?, ?, ?, ?)
        ''', (session_id, source, ts, len(keywords)))

        cursor.execute('DELETE FROM session_keywords WHERE session_id = ?', (session_id,))
        for idx, kw in enumerate(keywords):
            cursor.execute('''
                INSERT INTO session_keywords (session_id, keyword, sort_order)
                VALUES (?, ?, ?)
            ''', (session_id, kw, idx))

def get_session(session_id: str):
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT id, source, ts, count FROM keyword_sessions WHERE id = ?', (session_id,))
        row = cursor.fetchone()
        if not row:
            return None

        cursor.execute('SELECT keyword FROM session_keywords WHERE session_id = ? ORDER BY sort_order', (session_id,))
        keywords = [r['keyword'] for r in cursor.fetchall()]

        return {
            'id': row['id'],
            'source': row['source'],
            'ts': row['ts'],
            'keywords': keywords
        }

def update_session_keywords(session_id: str, keywords: list):
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT source, ts FROM keyword_sessions WHERE id = ?', (session_id,))
        row = cursor.fetchone()
        if not row:
            return False

        cursor.execute('DELETE FROM session_keywords WHERE session_id = ?', (session_id,))
        for idx, kw in enumerate(keywords):
            cursor.execute('''
                INSERT INTO session_keywords (session_id, keyword, sort_order)
                VALUES (?, ?, ?)
            ''', (session_id, kw, idx))

        cursor.execute('''
            UPDATE keyword_sessions
            SET count = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (len(keywords), session_id))

        return True

def delete_session(session_id: str):
    folder = os.path.join(SESSIONS_DIR, session_id)
    if os.path.isdir(folder):
        shutil.rmtree(folder)

    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('DELETE FROM session_keywords WHERE session_id = ?', (session_id,))
        cursor.execute('DELETE FROM keyword_sessions WHERE id = ?', (session_id,))

    return True

def batch_delete_sessions(session_ids: list):
    for sid in session_ids:
        delete_session(sid)
    return True

def add_combination(keyword: str, source: str, ts: str):
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO keyword_combinations (keyword, source, ts)
            VALUES (?, ?, ?)
        ''', (keyword, source, ts))

def save_keywords_to_file(keywords: list):
    KEYWORDS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'keywords.txt')
    with open(KEYWORDS_FILE_PATH, 'a', encoding='utf-8') as f:
        f.write(','.join(keywords) + "\n")
