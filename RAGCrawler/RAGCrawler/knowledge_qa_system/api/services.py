import os
import json
import shutil
from typing import Optional, List, Dict, Any
from ..database import get_db_connection
from .response import ValidationError, NotFoundError, ConflictError

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RECORDS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'records.jsonl')
COMBINATIONS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'combinations.jsonl')
SESSIONS_DIR = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'sessions')
KEYWORDS_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'keywords', 'keywords.txt')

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

def re_split(text: str):
    import re
    return re.split(r'[，,;\n]+', text)

class KeywordSessionService:
    @staticmethod
    def get_all_sessions(page: int = 1, page_size: int = 8) -> Dict[str, Any]:
        _ensure_file()
        with get_db_connection() as conn:
            cursor = conn.cursor()

            cursor.execute('SELECT COUNT(*) FROM keyword_sessions')
            total = cursor.fetchone()['count']

            offset = (page - 1) * page_size
            cursor.execute('''
                SELECT id, source, ts, count
                FROM keyword_sessions
                ORDER BY ts DESC
                LIMIT %s OFFSET %s
            ''', (page_size, offset))
            rows = cursor.fetchall()

            items = []
            for row in rows:
                session_id = row['id']
                cursor.execute('SELECT keyword FROM session_keywords WHERE session_id = %s ORDER BY sort_order', (session_id,))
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

    @staticmethod
    def get_session(session_id: str) -> Optional[Dict[str, Any]]:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT id, source, ts, count FROM keyword_sessions WHERE id = %s', (session_id,))
            row = cursor.fetchone()
            if not row:
                return None

            cursor.execute('SELECT keyword FROM session_keywords WHERE session_id = %s ORDER BY sort_order', (session_id,))
            keywords = [r['keyword'] for r in cursor.fetchall()]

            return {
                'id': row['id'],
                'source': row['source'],
                'ts': row['ts'],
                'keywords': keywords
            }

    @staticmethod
    def create_session(source: str, keywords: List[str], ts: str = None) -> str:
        if not ts:
            from datetime import datetime
            ts = datetime.utcnow().isoformat(timespec='seconds') + 'Z'

        session_id = f"{ts.replace(':', '-').replace('.', '-')}-{_slug(source)}"

        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO keyword_sessions (id, source, ts, count)
                VALUES (%s, %s, %s, %s)
            ''', (session_id, source, ts, len(keywords)))

            if keywords:
                keyword_data = [(session_id, kw, idx) for idx, kw in enumerate(keywords)]
                cursor.executemany('''
                    INSERT INTO session_keywords (session_id, keyword, sort_order)
                    VALUES (%s, %s, %s)
                ''', keyword_data)

        _save_session_to_file(source, keywords, ts)

        _ensure_file()
        with open(RECORDS_FILE_PATH, 'a', encoding='utf-8') as rf:
            record = {'source': source, 'keywords': keywords, 'ts': ts}
            rf.write(json.dumps(record, ensure_ascii=False) + "\n")

        return session_id

    @staticmethod
    def update_session(session_id: str, keywords: List[str] = None, name: str = None) -> bool:
        session = KeywordSessionService.get_session(session_id)
        if not session:
            return False

        ts = session.get('ts') or ''

        if keywords is not None:
            with get_db_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('DELETE FROM session_keywords WHERE session_id = %s', (session_id,))
                if keywords:
                    keyword_data = [(session_id, kw, idx) for idx, kw in enumerate(keywords)]
                    cursor.executemany('''
                        INSERT INTO session_keywords (session_id, keyword, sort_order)
                        VALUES (%s, %s, %s)
                    ''', keyword_data)

                cursor.execute('''
                    UPDATE keyword_sessions
                    SET count = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                ''', (len(keywords), session_id))

            for kw in keywords:
                if kw and (' OR ' in kw or ' AND ' in kw or ' NOT ' in kw or '(' in kw):
                    KeywordCombinationService.add_combination(kw, name or session.get('source', ''), ts)

        if name:
            _ensure_file()
            folder = os.path.join(SESSIONS_DIR, session_id)
            if os.path.isdir(folder):
                p_meta = os.path.join(folder, 'meta.json')
                try:
                    with open(p_meta, 'r', encoding='utf-8') as f:
                        meta = json.load(f)
                except Exception:
                    meta = {'source': session.get('source', ''), 'ts': ts}
                meta['source'] = name
                with open(p_meta, 'w', encoding='utf-8') as f:
                    f.write(json.dumps(meta, ensure_ascii=False))
            else:
                _save_session_to_file(name, keywords if keywords else session.get('keywords', []), ts)

            _update_records_file(ts, keywords if keywords else session.get('keywords', []), name)

        return True

    @staticmethod
    def delete_session(session_id: str) -> bool:
        folder = os.path.join(SESSIONS_DIR, session_id)
        if os.path.isdir(folder):
            shutil.rmtree(folder)

        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM session_keywords WHERE session_id = %s', (session_id,))
            cursor.execute('DELETE FROM keyword_sessions WHERE id = %s', (session_id,))

        return True

    @staticmethod
    def batch_delete_sessions(session_ids: List[str]) -> int:
        deleted = 0
        for sid in session_ids:
            if KeywordSessionService.delete_session(sid):
                deleted += 1
        return deleted

    @staticmethod
    def export_keywords() -> List[str]:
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

    @staticmethod
    def delete_keyword(keyword: str) -> bool:
        kws = KeywordSessionService.export_keywords()
        kws = [k for k in kws if k != keyword]
        _ensure_file()
        with open(KEYWORDS_FILE_PATH, 'w', encoding='utf-8') as f:
            f.write(','.join(kws) + "\n")
        return True


class KeywordCombinationService:
    @staticmethod
    def add_combination(keyword: str, source: str = '', ts: str = ''):
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO keyword_combinations (keyword, source, ts)
                VALUES (%s, %s, %s)
            ''', (keyword, source, ts))

    @staticmethod
    def get_all_combinations():
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT id, keyword, source, ts FROM keyword_combinations ORDER BY id DESC')
            rows = cursor.fetchall()
            return [{'id': row['id'], 'keyword': row['keyword'], 'source': row['source'], 'ts': row['ts']} for row in rows]


def _save_session_to_file(source: str, keywords: list, ts: str):
    folder = os.path.join(SESSIONS_DIR, f"{ts.replace(':', '-').replace('.', '-')}-{_slug(source)}")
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


def _update_records_file(ts: str, keywords: list, name: str):
    try:
        if not ts or not os.path.exists(RECORDS_FILE_PATH):
            return

        new_lines = []
        with open(RECORDS_FILE_PATH, 'r', encoding='utf-8') as rf:
            for line in rf:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if obj.get('ts') == ts:
                        obj['keywords'] = [s for s in keywords if s]
                        obj['source'] = name or obj.get('source', '')
                        new_lines.append(json.dumps(obj, ensure_ascii=False))
                    else:
                        new_lines.append(s)
                except Exception:
                    new_lines.append(s)
        with open(RECORDS_FILE_PATH, 'w', encoding='utf-8') as rf:
            rf.write("\n".join(new_lines) + "\n")
    except Exception:
        pass
