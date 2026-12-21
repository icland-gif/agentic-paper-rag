from flask import Blueprint, render_template, jsonify, request, send_from_directory, send_file, abort, make_response
import os
import requests
import shutil
import threading
import time
import uuid
import json
import io
import zipfile
import tempfile
from dotenv import load_dotenv, set_key, find_dotenv
import datetime
from ..utils.local_rag_client import (
    create_dataset, upload_file_to_dataset, upload_local_file_to_dataset,
    get_datasets, get_dataset_documents, run_documents_parsing, delete_dataset, delete_dataset_documents, update_dataset,
    enable_dataset_document, disable_dataset_document, delete_dataset_documents_by_ids,
    create_local_chat, get_local_chats, get_local_chat, update_local_chat,
    delete_local_chat, create_local_session, chat_completion_local, clear_minirag_cache
)

# 加载环境变量
load_dotenv()

# 动态获取项目根目录
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 定义爬取文件目录
CRAWLED_DIR = os.path.join(BASE_DIR, 'data', 'crawled_papers')
LOCAL_RAG_DATASETS_DIR = os.path.join(BASE_DIR, 'data', 'local_rag', 'datasets')
LOCAL_RAG_META_DIR = os.path.join(BASE_DIR, 'data', 'local_rag')
KB_HISTORY_FILE = os.path.join(LOCAL_RAG_META_DIR, 'kb_history.json')
KB_VERSION_DIR = os.path.join(LOCAL_RAG_META_DIR, 'kb_versions')
# 聊天记录保存目录
CHAT_HISTORY_DIR = os.path.join(BASE_DIR, 'data', 'chat_histories')
# 聊天会话元数据保存目录
CHAT_METADATA_DIR = os.path.join(BASE_DIR, 'data', 'chat_metadata')

# 系统日志列表
SYSTEM_LOGS = []
PARSE_TASKS = {}
PARSE_TASK_LOCK = threading.Lock()
PARSE_SCHEDULES = {}
PARSE_SCHEDULE_LOCK = threading.Lock()
PARSE_SCHEDULE_MIN_INTERVAL_SEC = max(10, int(os.getenv('PARSE_SCHEDULE_MIN_INTERVAL_SEC', '30')))
PARSE_SCHEDULE_MAX_BATCH = max(1, int(os.getenv('PARSE_SCHEDULE_MAX_BATCH', '50')))
CACHE_LOCK = threading.Lock()
LOCAL_API_CACHE = {}
LOCAL_API_CACHE_MAX_ITEMS = max(200, int(os.getenv('API_CACHE_LOCAL_MAX_ITEMS', '2000')))
API_CACHE_PREFIX = 'api-cache:'
API_CACHE_BACKEND = (os.getenv('API_CACHE_BACKEND') or 'auto').strip().lower()
API_CACHE_REDIS_URL = (os.getenv('API_CACHE_REDIS_URL') or os.getenv('REDIS_URL') or 'redis://127.0.0.1:6379/0').strip()
API_CACHE_TTL_KB_LIST = max(3, int(os.getenv('API_CACHE_TTL_KB_LIST', '20')))
API_CACHE_TTL_KB_DOCS = max(2, int(os.getenv('API_CACHE_TTL_KB_DOCS', '8')))
API_CACHE_TTL_CRAWLED_FILES = max(10, int(os.getenv('API_CACHE_TTL_CRAWLED_FILES', '120')))
API_CACHE_TTL_FILES_LIST = max(3, int(os.getenv('API_CACHE_TTL_FILES_LIST', '15')))
_REDIS_CACHE_UNAVAILABLE = False
_REDIS_CACHE_CLIENT = None
CACHE_METRICS_LOCK = threading.Lock()
CACHE_METRICS = {
    'hits': 0,
    'misses': 0,
    'local_hits': 0,
    'redis_hits': 0,
    'sets': 0,
    'deletes': 0,
    'errors': 0,
    'last_reset': int(time.time())
}
CACHE_METRICS_BY_SCOPE = {}


def _get_redis_cache_client():
    global _REDIS_CACHE_CLIENT, _REDIS_CACHE_UNAVAILABLE
    if API_CACHE_BACKEND == 'memory':
        return None
    if _REDIS_CACHE_UNAVAILABLE:
        return None
    if _REDIS_CACHE_CLIENT is not None:
        return _REDIS_CACHE_CLIENT
    try:
        import redis
        client = redis.from_url(API_CACHE_REDIS_URL, decode_responses=True, socket_connect_timeout=0.4, socket_timeout=0.4)
        client.ping()
        _REDIS_CACHE_CLIENT = client
        return _REDIS_CACHE_CLIENT
    except Exception:
        _REDIS_CACHE_UNAVAILABLE = True
        return None


def _cleanup_local_cache_locked(now_ts):
    expired_keys = [k for k, v in LOCAL_API_CACHE.items() if (v.get('expire_at') or 0) <= now_ts]
    for key in expired_keys:
        LOCAL_API_CACHE.pop(key, None)
    if len(LOCAL_API_CACHE) <= LOCAL_API_CACHE_MAX_ITEMS:
        return
    sorted_items = sorted(LOCAL_API_CACHE.items(), key=lambda x: x[1].get('expire_at') or 0)
    remove_count = len(LOCAL_API_CACHE) - LOCAL_API_CACHE_MAX_ITEMS
    for i in range(max(0, remove_count)):
        LOCAL_API_CACHE.pop(sorted_items[i][0], None)


def _cache_scope(cache_key):
    raw = str(cache_key or '').strip()
    if not raw:
        return 'unknown'
    parts = raw.split(':')
    if len(parts) >= 2:
        return f'{parts[0]}:{parts[1]}'
    return parts[0]


def _cache_metric_incr(metric, cache_key=None, step=1):
    if step <= 0:
        return
    scope = _cache_scope(cache_key)
    with CACHE_METRICS_LOCK:
        CACHE_METRICS[metric] = int(CACHE_METRICS.get(metric) or 0) + int(step)
        metric_map = CACHE_METRICS_BY_SCOPE.setdefault(scope, {})
        metric_map[metric] = int(metric_map.get(metric) or 0) + int(step)


def _cache_metrics_snapshot():
    with CACHE_METRICS_LOCK:
        base = dict(CACHE_METRICS)
        by_scope = {k: dict(v) for k, v in CACHE_METRICS_BY_SCOPE.items()}
    return base, by_scope


def _cache_metrics_reset():
    with CACHE_METRICS_LOCK:
        for key in ('hits', 'misses', 'local_hits', 'redis_hits', 'sets', 'deletes', 'errors'):
            CACHE_METRICS[key] = 0
        CACHE_METRICS['last_reset'] = int(time.time())
        CACHE_METRICS_BY_SCOPE.clear()


def _cache_get_json(cache_key):
    now_ts = time.time()
    with CACHE_LOCK:
        record = LOCAL_API_CACHE.get(cache_key)
        if record and (record.get('expire_at') or 0) > now_ts:
            _cache_metric_incr('hits', cache_key)
            _cache_metric_incr('local_hits', cache_key)
            return record.get('value')
        if record:
            LOCAL_API_CACHE.pop(cache_key, None)
    client = _get_redis_cache_client()
    if not client:
        _cache_metric_incr('misses', cache_key)
        return None
    try:
        raw = client.get(f'{API_CACHE_PREFIX}{cache_key}')
        if not raw:
            _cache_metric_incr('misses', cache_key)
            return None
        payload = json.loads(raw)
        ttl_left = client.ttl(f'{API_CACHE_PREFIX}{cache_key}')
        if ttl_left and ttl_left > 0:
            with CACHE_LOCK:
                LOCAL_API_CACHE[cache_key] = {
                    'expire_at': now_ts + ttl_left,
                    'value': payload
                }
                _cleanup_local_cache_locked(now_ts)
        _cache_metric_incr('hits', cache_key)
        _cache_metric_incr('redis_hits', cache_key)
        return payload
    except Exception:
        _cache_metric_incr('errors', cache_key)
        _cache_metric_incr('misses', cache_key)
        return None


def _cache_set_json(cache_key, payload, ttl_seconds):
    ttl = max(1, int(ttl_seconds or 1))
    now_ts = time.time()
    with CACHE_LOCK:
        LOCAL_API_CACHE[cache_key] = {
            'expire_at': now_ts + ttl,
            'value': payload
        }
        _cleanup_local_cache_locked(now_ts)
    _cache_metric_incr('sets', cache_key)
    client = _get_redis_cache_client()
    if not client:
        return
    try:
        client.setex(f'{API_CACHE_PREFIX}{cache_key}', ttl, json.dumps(payload, ensure_ascii=False))
    except Exception:
        pass


def _cache_delete_prefixes(prefixes):
    prefix_list = [p for p in (prefixes or []) if p]
    if not prefix_list:
        return
    with CACHE_LOCK:
        keys = list(LOCAL_API_CACHE.keys())
        local_removed = 0
        for cache_key in keys:
            if any(cache_key.startswith(one) for one in prefix_list):
                LOCAL_API_CACHE.pop(cache_key, None)
                local_removed += 1
    client = _get_redis_cache_client()
    deleted_total = local_removed
    if not client:
        if deleted_total > 0:
            _cache_metric_incr('deletes', None, deleted_total)
        return
    for prefix in prefix_list:
        cursor = 0
        pattern = f'{API_CACHE_PREFIX}{prefix}*'
        try:
            while True:
                cursor, found = client.scan(cursor=cursor, match=pattern, count=500)
                if found:
                    deleted_total += int(client.delete(*found) or 0)
                if cursor == 0:
                    break
        except Exception:
            _cache_metric_incr('errors', prefix)
            break
    if deleted_total > 0:
        _cache_metric_incr('deletes', None, deleted_total)


def _cache_response(payload, ttl_seconds, is_hit):
    response = jsonify(payload)
    response.headers['Cache-Control'] = f'private, max-age={max(1, int(ttl_seconds or 1))}'
    response.headers['X-Server-Cache'] = 'HIT' if is_hit else 'MISS'
    return response


def _kb_docs_cache_key(kb_id, page, page_size):
    return f'kb:docs:{kb_id}:p{page}:s{page_size}'


def _invalidate_knowledge_cache(kb_id=None):
    prefixes = ['kb:list:v1', 'kb:crawled-files:v1']
    if kb_id:
        prefixes.append(f'kb:docs:{kb_id}:')
    _cache_delete_prefixes(prefixes)


def _invalidate_files_cache():
    _cache_delete_prefixes(['files:list:v1'])


def _ensure_kb_meta_paths():
    os.makedirs(LOCAL_RAG_META_DIR, exist_ok=True)
    os.makedirs(KB_VERSION_DIR, exist_ok=True)


def _load_json_file(path, default_value):
    try:
        if not os.path.exists(path):
            return default_value
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default_value


def _save_json_file(path, payload):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _safe_name(name):
    raw = str(name or '').strip()
    if not raw:
        return 'knowledge_base'
    keep = []
    for ch in raw:
        if ch.isalnum() or ch in ('-', '_', '.', ' '):
            keep.append(ch)
    cleaned = ''.join(keep).strip().replace(' ', '_')
    return cleaned or 'knowledge_base'


def _all_datasets():
    res = get_datasets(page=1, page_size=10000)
    if res.get('code') != 0:
        return []
    return list(res.get('data', []) or [])


def _find_dataset(kb_id):
    for item in _all_datasets():
        if str(item.get('id')) == str(kb_id):
            return item
    return None


def _load_kb_history():
    _ensure_kb_meta_paths()
    return _load_json_file(KB_HISTORY_FILE, [])


def _append_kb_history(entry):
    history = _load_kb_history()
    history.insert(0, entry)
    if len(history) > 4000:
        history = history[:4000]
    _save_json_file(KB_HISTORY_FILE, history)


def _dataset_snapshot_payload(kb_id):
    ds = _find_dataset(kb_id) or {}
    docs_res = get_dataset_documents(kb_id, page=1, page_size=20000)
    docs = docs_res.get('data', {}).get('docs', []) if docs_res.get('code') == 0 else []
    return {
        'kb_id': str(kb_id),
        'kb_name': ds.get('name') or '',
        'snapshot_time': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'dataset': {
            'id': ds.get('id'),
            'name': ds.get('name'),
            'create_time': ds.get('create_time'),
            'create_date': ds.get('create_date')
        },
        'documents': docs,
        'doc_count': len(docs)
    }


def _create_kb_version(kb_id, action, extra=None):
    _ensure_kb_meta_paths()
    version_id = f"v{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    kb_dir = os.path.join(KB_VERSION_DIR, str(kb_id))
    os.makedirs(kb_dir, exist_ok=True)
    payload = _dataset_snapshot_payload(kb_id)
    payload['version_id'] = version_id
    payload['action'] = str(action or 'snapshot')
    payload['extra'] = extra or {}
    _save_json_file(os.path.join(kb_dir, f'{version_id}.json'), payload)
    return version_id


def _record_kb_event(event_type, kb_id=None, kb_name=None, detail=None, create_version=False):
    version_id = None
    if create_version and kb_id:
        try:
            version_id = _create_kb_version(kb_id, event_type, detail or {})
        except Exception:
            version_id = None
    event = {
        'id': uuid.uuid4().hex,
        'event_type': str(event_type or 'unknown'),
        'kb_id': str(kb_id or ''),
        'kb_name': str(kb_name or ''),
        'detail': detail or {},
        'version_id': version_id,
        'timestamp': int(time.time() * 1000),
        'time_str': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    }
    try:
        _append_kb_history(event)
    except Exception:
        pass
    return event


def _list_kb_versions(kb_id, limit=50):
    kb_dir = os.path.join(KB_VERSION_DIR, str(kb_id))
    if not os.path.isdir(kb_dir):
        return []
    rows = []
    for name in os.listdir(kb_dir):
        if not name.endswith('.json'):
            continue
        payload = _load_json_file(os.path.join(kb_dir, name), {})
        if not payload:
            continue
        rows.append({
            'version_id': payload.get('version_id') or name[:-5],
            'action': payload.get('action') or 'snapshot',
            'doc_count': int(payload.get('doc_count') or 0),
            'kb_name': payload.get('kb_name') or '',
            'time_str': payload.get('snapshot_time') or '',
            'timestamp': int(payload.get('timestamp') or 0),
            'extra': payload.get('extra') or {}
        })
    rows.sort(key=lambda x: str(x.get('version_id') or ''), reverse=True)
    return rows[:max(1, int(limit or 50))]


class _MemoryUploadFile:
    def __init__(self, filename, content_bytes):
        self.filename = filename
        self._content = content_bytes or b''

    def read(self):
        return self._content


def _allowed_kb_file(filename):
    ext = os.path.splitext(str(filename or '').lower())[1]
    return ext in ('.pdf', '.doc', '.docx', '.txt', '.md')


def _collect_importable_files(root_dir):
    rows = []
    for root, _, files in os.walk(root_dir):
        for name in files:
            if _allowed_kb_file(name):
                rows.append(os.path.join(root, name))
    return rows


def _resolve_unique_kb_name(base_name):
    desired = (base_name or '导入知识库').strip() or '导入知识库'
    existing_names = {str(one.get('name') or '').strip() for one in _all_datasets()}
    if desired not in existing_names:
        return desired
    suffix = datetime.datetime.now().strftime('%Y%m%d%H%M%S')
    candidate = f'{desired}_{suffix}'
    if candidate not in existing_names:
        return candidate
    for i in range(2, 200):
        one = f'{candidate}_{i}'
        if one not in existing_names:
            return one
    return f'{desired}_{uuid.uuid4().hex[:6]}'


def _write_dataset_dir_to_zip(zip_file, kb_id, root_prefix):
    dataset_dir = os.path.join(LOCAL_RAG_DATASETS_DIR, str(kb_id))
    if not os.path.isdir(dataset_dir):
        return
    for root, _, files in os.walk(dataset_dir):
        for name in files:
            full = os.path.join(root, name)
            rel = os.path.relpath(full, dataset_dir).replace('\\', '/')
            zip_file.write(full, f'{root_prefix}/{rel}')

RAG_PROVIDER_CATALOG = [
    {
        "id": "openai",
        "name": "OpenAI",
        "tags": ["LLM", "TEXT EMBEDDING", "TEXT RE-RANK", "TTS", "SPEECH2TEXT", "MODERATION"],
        "default_base_url": "https://api.openai.com/v1",
        "models": ["gpt-4o-mini", "gpt-4.1-mini", "text-embedding-3-large", "text-embedding-3-small"],
    },
    {
        "id": "anthropic",
        "name": "Anthropic",
        "tags": ["LLM"],
        "default_base_url": "https://api.anthropic.com/v1",
        "models": ["claude-3-5-sonnet", "claude-3-5-haiku"],
    },
    {
        "id": "gemini",
        "name": "Gemini",
        "tags": ["LLM", "TEXT EMBEDDING", "IMAGE2TEXT"],
        "default_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "models": ["gemini-1.5-pro", "gemini-1.5-flash", "text-embedding-004"],
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "tags": ["LLM"],
        "default_base_url": "https://api.deepseek.com/v1",
        "models": ["deepseek-chat", "deepseek-reasoner"],
    },
    {
        "id": "moonshot",
        "name": "Moonshot",
        "tags": ["LLM", "TEXT EMBEDDING", "IMAGE2TEXT"],
        "default_base_url": "https://api.moonshot.cn/v1",
        "models": ["moonshot-v1-8k", "moonshot-v1-32k", "moonshot-v1-128k"],
    },
    {
        "id": "siliconflow",
        "name": "SiliconFlow",
        "tags": ["LLM", "TEXT EMBEDDING", "TEXT RE-RANK"],
        "default_base_url": "https://api.siliconflow.cn/v1",
        "models": ["THUDM/GLM-4-9B-0414", "BAAI/bge-m3", "Qwen/Qwen3-Embedding-0.6B", "deepseek-chat"],
    },
]

RAG_PROVIDER_ENV_MAP = {
    "openai": ("OPENAI_API_KEY", "OPENAI_API_BASE"),
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"),
    "gemini": ("GEMINI_API_KEY", "GEMINI_BASE_URL"),
    "deepseek": ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"),
    "moonshot": ("MOONSHOT_API_KEY", "MOONSHOT_BASE_URL"),
    "siliconflow": ("SILICONFLOW_API_KEY", "SILICONFLOW_BASE_URL"),
}


def log_event(message, level='info'):
    """记录系统日志"""
    timestamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    log_entry = {
        'timestamp': timestamp,
        'message': message,
        'level': level
    }
    SYSTEM_LOGS.insert(0, log_entry)
    # 保留最近100条
    if len(SYSTEM_LOGS) > 100:
        SYSTEM_LOGS.pop()
    print(f"[{timestamp}] [{level.upper()}] {message}")


def _new_parse_task(kb_id, doc_ids):
    task_id = uuid.uuid4().hex
    payload = {
        'task_id': task_id,
        'kb_id': kb_id,
        'doc_ids': list(doc_ids or []),
        'total': len(doc_ids or []),
        'state': 'queued',
        'message': '解析任务排队中',
        'created_at': int(time.time() * 1000),
        'started_at': None,
        'finished_at': None
    }
    with PARSE_TASK_LOCK:
        PARSE_TASKS[task_id] = payload
    return payload


def _find_active_parse_task(kb_id):
    with PARSE_TASK_LOCK:
        task_ids = [str(one.get('task_id')) for one in PARSE_TASKS.values() if str(one.get('kb_id')) == str(kb_id) and one.get('task_id')]
    for task_id in task_ids:
        _get_task_progress(task_id)
    with PARSE_TASK_LOCK:
        for one in sorted(PARSE_TASKS.values(), key=lambda x: int(x.get('created_at') or 0), reverse=True):
            if str(one.get('kb_id')) != str(kb_id):
                continue
            if str(one.get('state') or '') in ('queued', 'running'):
                return dict(one)
    return None


def _get_task_progress(task_id):
    with PARSE_TASK_LOCK:
        task = dict(PARSE_TASKS.get(task_id) or {})
    if not task:
        return None
    kb_id = task.get('kb_id')
    doc_ids = task.get('doc_ids') or []
    total = int(task.get('total') or len(doc_ids))
    done = 0
    success = 0
    failed = 0
    running = 0
    pending = 0
    chunk_done = 0
    chunk_total = 0
    running_percent_sum = 0
    if kb_id and doc_ids:
        docs_res = get_dataset_documents(kb_id, page=1, page_size=10000)
        docs = docs_res.get('data', {}).get('docs', []) if docs_res.get('code') == 0 else []
        doc_map = {str(d.get('id')): d for d in docs}
        for doc_id in doc_ids:
            one = doc_map.get(str(doc_id))
            if not one:
                pending += 1
                continue
            one_chunk_total = max(0, int(one.get('chunk_total') or one.get('chunk_count') or 0))
            one_chunk_done = max(0, int(one.get('chunk_done') or 0))
            if one_chunk_total > 0:
                chunk_total += one_chunk_total
                chunk_done += min(one_chunk_done, one_chunk_total)
            run_state = str(one.get('run') or one.get('run_status') or '').upper()
            one_percent = max(0, min(100, int(one.get('parse_percent') or one.get('progress') or 0)))
            parsed_ok = _is_doc_parsed(one)
            if run_state in ('PROCESSING', 'RUNNING'):
                running += 1
                running_percent_sum += one_percent
            elif run_state == 'FAILED':
                failed += 1
                done += 1
            elif run_state == 'DONE':
                if parsed_ok:
                    success += 1
                else:
                    failed += 1
                done += 1
            elif parsed_ok:
                success += 1
                done += 1
            else:
                pending += 1
    else:
        total = 0
    if chunk_total > 0:
        percent = int((chunk_done * 100) / chunk_total)
    elif total > 0:
        percent = int(((done * 100) + running_percent_sum) / total)
    else:
        percent = 0
    now_ms = int(time.time() * 1000)
    progress_key = f'{done}:{failed}:{running}:{pending}:{chunk_done}:{chunk_total}:{percent}'
    last_key = str(task.get('last_progress_key') or '')
    if progress_key != last_key:
        task['last_progress_key'] = progress_key
        if last_key:
            task['last_progress_at'] = now_ms
        else:
            task['last_progress_at'] = int(task.get('started_at') or task.get('created_at') or now_ms)
    elif not task.get('last_progress_at'):
        task['last_progress_at'] = int(task.get('started_at') or task.get('created_at') or now_ms)
    task['progress'] = {
        'total': total,
        'done': done,
        'success': success,
        'failed': failed,
        'running': running,
        'pending': pending,
        'chunk_done': chunk_done,
        'chunk_total': chunk_total,
        'percent': percent
    }
    if task.get('state') in ('queued', 'running') and total > 0 and done >= total:
        task['state'] = 'completed' if failed == 0 else 'completed_with_errors'
        task['message'] = f'解析完成：成功 {success}，失败 {failed}'
        task['finished_at'] = now_ms
        with PARSE_TASK_LOCK:
            PARSE_TASKS[task_id] = task
    elif task.get('state') in ('queued', 'running') and total > 0:
        try:
            stale_ms = max(60000, int(os.getenv('PARSE_TASK_STALE_MS') or '600000'))
        except Exception:
            stale_ms = 600000
        last_progress_at = int(task.get('last_progress_at') or now_ms)
        if now_ms - last_progress_at >= stale_ms:
            task['state'] = 'failed'
            task['message'] = '解析任务长时间无进度，请重新发起解析'
            task['finished_at'] = now_ms
            with PARSE_TASK_LOCK:
                PARSE_TASKS[task_id] = task
    return task


def _run_parse_task(task_id, kb_id, doc_ids):
    with PARSE_TASK_LOCK:
        if task_id not in PARSE_TASKS:
            return
        PARSE_TASKS[task_id]['state'] = 'running'
        PARSE_TASKS[task_id]['message'] = '解析中'
        PARSE_TASKS[task_id]['started_at'] = int(time.time() * 1000)
    try:
        run_res = run_documents_parsing(kb_id, doc_ids)
        success = run_res.get('code') == 0
        with PARSE_TASK_LOCK:
            if task_id in PARSE_TASKS:
                if success:
                    PARSE_TASKS[task_id]['state'] = 'running'
                    PARSE_TASKS[task_id]['message'] = run_res.get('message') or '解析任务已提交，正在处理中'
                else:
                    PARSE_TASKS[task_id]['state'] = 'failed'
                    PARSE_TASKS[task_id]['message'] = run_res.get('message') or '解析失败'
                    PARSE_TASKS[task_id]['finished_at'] = int(time.time() * 1000)
    except Exception as e:
        with PARSE_TASK_LOCK:
            if task_id in PARSE_TASKS:
                PARSE_TASKS[task_id]['state'] = 'failed'
                PARSE_TASKS[task_id]['message'] = f'解析异常: {e}'
                PARSE_TASKS[task_id]['finished_at'] = int(time.time() * 1000)


def _normalize_schedule_interval_minutes(value):
    try:
        interval_minutes = float(value)
    except Exception:
        interval_minutes = 1.0
    interval_seconds = int(interval_minutes * 60)
    interval_seconds = max(PARSE_SCHEDULE_MIN_INTERVAL_SEC, interval_seconds)
    interval_seconds = min(86400, interval_seconds)
    return interval_seconds


def _normalize_schedule_batch_size(value):
    try:
        batch_size = int(value)
    except Exception:
        batch_size = 4
    return max(1, min(PARSE_SCHEDULE_MAX_BATCH, batch_size))


def _select_schedulable_doc_ids(docs, batch_size):
    selected = []
    for one in docs or []:
        doc_id = one.get('id')
        if not doc_id:
            continue
        if str(one.get('status', '')).strip() != '1':
            continue
        run_state = str(one.get('run') or one.get('run_status') or '').strip().upper()
        if run_state in ('RUNNING', 'PROCESSING'):
            continue
        if _is_doc_parsed(one):
            continue
        selected.append(str(doc_id))
        if len(selected) >= batch_size:
            break
    return selected


def _start_parse_task(kb_id, doc_ids):
    task = _new_parse_task(kb_id, doc_ids)
    worker = threading.Thread(target=_run_parse_task, args=(task['task_id'], kb_id, doc_ids), daemon=True)
    worker.start()
    return task


def _schedule_public_view(schedule):
    if not schedule:
        return None
    now_ms = int(time.time() * 1000)
    next_run_at = int(schedule.get('next_run_at') or 0)
    return {
        'kb_id': schedule.get('kb_id'),
        'enabled': bool(schedule.get('enabled')),
        'interval_seconds': int(schedule.get('interval_seconds') or 0),
        'interval_minutes': round((int(schedule.get('interval_seconds') or 0) / 60.0), 2),
        'batch_size': int(schedule.get('batch_size') or 0),
        'next_run_at': next_run_at,
        'next_run_in_seconds': max(0, int((next_run_at - now_ms) / 1000)) if next_run_at > 0 else 0,
        'last_run_at': int(schedule.get('last_run_at') or 0),
        'last_task_id': schedule.get('last_task_id') or '',
        'last_message': schedule.get('last_message') or '',
        'trigger_count': int(schedule.get('trigger_count') or 0),
        'updated_at': int(schedule.get('updated_at') or 0),
    }


def _run_parse_schedule_loop(kb_id):
    while True:
        with PARSE_SCHEDULE_LOCK:
            schedule = PARSE_SCHEDULES.get(str(kb_id))
            if not schedule or not schedule.get('enabled'):
                return
            interval_seconds = int(schedule.get('interval_seconds') or 60)
            batch_size = int(schedule.get('batch_size') or 4)
            next_run_at = int(schedule.get('next_run_at') or 0)
        now_ms = int(time.time() * 1000)
        if next_run_at > now_ms:
            time.sleep(min(1.0, (next_run_at - now_ms) / 1000.0))
            continue
        active_task = _find_active_parse_task(kb_id)
        if active_task:
            with PARSE_SCHEDULE_LOCK:
                latest = PARSE_SCHEDULES.get(str(kb_id))
                if latest and latest.get('enabled'):
                    latest['next_run_at'] = int(time.time() * 1000) + 3000
                    latest['last_message'] = '检测到已有解析任务，自动顺延调度'
                    latest['updated_at'] = int(time.time() * 1000)
                    PARSE_SCHEDULES[str(kb_id)] = latest
            time.sleep(1.0)
            continue
        docs_res = get_dataset_documents(kb_id, page=1, page_size=10000)
        if docs_res.get('code') != 0:
            with PARSE_SCHEDULE_LOCK:
                latest = PARSE_SCHEDULES.get(str(kb_id))
                if latest and latest.get('enabled'):
                    latest['next_run_at'] = int(time.time() * 1000) + (interval_seconds * 1000)
                    latest['last_message'] = docs_res.get('message') or '获取文档失败'
                    latest['updated_at'] = int(time.time() * 1000)
                    PARSE_SCHEDULES[str(kb_id)] = latest
            time.sleep(1.0)
            continue
        docs = docs_res.get('data', {}).get('docs', [])
        doc_ids = _select_schedulable_doc_ids(docs, batch_size)
        if not doc_ids:
            with PARSE_SCHEDULE_LOCK:
                latest = PARSE_SCHEDULES.get(str(kb_id))
                if latest and latest.get('enabled'):
                    latest['next_run_at'] = int(time.time() * 1000) + (interval_seconds * 1000)
                    latest['last_run_at'] = int(time.time() * 1000)
                    latest['last_message'] = '当前没有待解析文档'
                    latest['updated_at'] = int(time.time() * 1000)
                    PARSE_SCHEDULES[str(kb_id)] = latest
            time.sleep(1.0)
            continue
        task = _start_parse_task(kb_id, doc_ids)
        with PARSE_SCHEDULE_LOCK:
            latest = PARSE_SCHEDULES.get(str(kb_id))
            if latest and latest.get('enabled'):
                latest['last_task_id'] = task.get('task_id')
                latest['last_run_at'] = int(time.time() * 1000)
                latest['next_run_at'] = int(time.time() * 1000) + (interval_seconds * 1000)
                latest['last_message'] = f"已触发解析 {len(doc_ids)} 篇"
                latest['trigger_count'] = int(latest.get('trigger_count') or 0) + 1
                latest['updated_at'] = int(time.time() * 1000)
                PARSE_SCHEDULES[str(kb_id)] = latest
        time.sleep(1.0)


def _enable_parse_schedule(kb_id, interval_seconds, batch_size):
    kb_key = str(kb_id)
    now_ms = int(time.time() * 1000)
    with PARSE_SCHEDULE_LOCK:
        prev = PARSE_SCHEDULES.get(kb_key) or {}
        schedule = {
            'kb_id': kb_key,
            'enabled': True,
            'interval_seconds': int(interval_seconds),
            'batch_size': int(batch_size),
            'next_run_at': now_ms,
            'last_run_at': int(prev.get('last_run_at') or 0),
            'last_task_id': prev.get('last_task_id') or '',
            'last_message': '定时解析已启用',
            'trigger_count': int(prev.get('trigger_count') or 0),
            'updated_at': now_ms,
        }
        PARSE_SCHEDULES[kb_key] = schedule
        existing_thread = prev.get('_thread')
        thread_alive = bool(existing_thread and getattr(existing_thread, 'is_alive', lambda: False)())
        if thread_alive:
            schedule['_thread'] = existing_thread
            PARSE_SCHEDULES[kb_key] = schedule
            return schedule
        worker = threading.Thread(target=_run_parse_schedule_loop, args=(kb_key,), daemon=True)
        schedule['_thread'] = worker
        PARSE_SCHEDULES[kb_key] = schedule
    worker.start()
    return schedule


def _disable_parse_schedule(kb_id):
    kb_key = str(kb_id)
    with PARSE_SCHEDULE_LOCK:
        schedule = PARSE_SCHEDULES.get(kb_key) or {}
        schedule['kb_id'] = kb_key
        schedule['enabled'] = False
        schedule['last_message'] = '定时解析已停止'
        schedule['updated_at'] = int(time.time() * 1000)
        PARSE_SCHEDULES[kb_key] = schedule
        return schedule


# 创建系统管理蓝图
system = Blueprint('system', __name__)


@system.route('/api/system/cache/metrics', methods=['GET'])
def get_cache_metrics():
    base, by_scope = _cache_metrics_snapshot()
    total = int(base.get('hits') or 0) + int(base.get('misses') or 0)
    hit_rate = round((int(base.get('hits') or 0) * 100.0 / total), 2) if total > 0 else 0.0
    with CACHE_LOCK:
        local_items = len(LOCAL_API_CACHE)
    payload = {
        'status': 'success',
        'data': {
            'summary': {
                **base,
                'total_requests': total,
                'hit_rate_percent': hit_rate
            },
            'scope_metrics': by_scope,
            'cache_backend': API_CACHE_BACKEND,
            'redis_available': bool(_get_redis_cache_client()),
            'local_cache_items': local_items
        }
    }
    return jsonify(payload)


@system.route('/api/system/cache/metrics/reset', methods=['POST'])
def reset_cache_metrics():
    _cache_metrics_reset()
    return jsonify({'status': 'success', 'message': '缓存指标已重置'})


def _normalize_provider(provider_id):
    pid = (provider_id or '').strip().lower()
    return pid if pid in RAG_PROVIDER_ENV_MAP else ''


def _normalize_retrieval_mode(mode):
    val = (mode or '').strip().lower()
    return 'strict' if val == 'strict' else 'fallback'


def _provider_display_name(provider_id):
    pid = _normalize_provider(provider_id)
    for item in RAG_PROVIDER_CATALOG:
        if item.get('id') == pid:
            return item.get('name') or pid
    return pid


def _mask_secret(secret_value):
    value = (secret_value or '').strip()
    if not value:
        return ''
    if len(value) <= 8:
        return '*' * len(value)
    return value[:4] + '*' * (len(value) - 8) + value[-4:]


def _provider_env_keys(provider_id):
    pid = _normalize_provider(provider_id)
    return RAG_PROVIDER_ENV_MAP.get(pid, ('', ''))


def _get_provider_runtime(provider_id):
    key_name, base_name = _provider_env_keys(provider_id)
    api_key = (os.getenv(key_name) or '').strip() if key_name else ''
    base_url = (os.getenv(base_name) or '').strip() if base_name else ''
    return {
        'provider': provider_id,
        'configured': bool(api_key),
        'api_key_masked': _mask_secret(api_key),
        'base_url': base_url,
        'key_env': key_name,
        'base_env': base_name
    }


def _set_env_value(env_file, key, value):
    final_value = '' if value is None else str(value)
    set_key(env_file, key, final_value)
    os.environ[key] = final_value


def _is_doc_parsed(doc):
    run_state = str(doc.get('run') or doc.get('run_status') or '').strip().upper()
    chunk_count = int(doc.get('chunk_count') or 0)
    chunk_total = int(doc.get('chunk_total') or chunk_count or 0)
    chunk_done = int(doc.get('chunk_done') or 0)
    if chunk_total > 0 and run_state == 'DONE' and chunk_done <= 0:
        chunk_done = chunk_total
    parse_percent = int(doc.get('parse_percent') or doc.get('progress') or 0)
    vector_status = str(doc.get('vector_status') or '').strip().upper()
    vector_ready = vector_status in {'INDEXED', 'DONE'}
    if not vector_ready:
        chunk_ids = doc.get('rag_chunk_ids')
        if isinstance(chunk_ids, list) and len(chunk_ids) > 0:
            vector_ready = True
    return (
        str(doc.get('status', '')).strip() == '1'
        and run_state == 'DONE'
        and chunk_total > 0
        and chunk_done >= chunk_total
        and chunk_count > 0
        and parse_percent >= 100
        and vector_ready
    )


def _resolve_rag_provider(kind='chat'):
    if kind == 'embedding':
        provider = _normalize_provider(os.getenv('RAG_EMBEDDING_PROVIDER'))
        if provider:
            return provider
        if os.getenv('SILICONFLOW_API_KEY') or os.getenv('DASHSCOPE_API_KEY'):
            return 'siliconflow'
        if os.getenv('OPENAI_API_KEY'):
            return 'openai'
        return 'openai'
    provider = _normalize_provider(os.getenv('RAG_CHAT_PROVIDER'))
    if provider:
        return provider
    if os.getenv('SILICONFLOW_API_KEY') or os.getenv('DASHSCOPE_API_KEY'):
        return 'siliconflow'
    if os.getenv('OPENAI_API_KEY'):
        return 'openai'
    return 'openai'




@system.route('/knowledge-base', methods=['GET'])
def knowledge_base():
    """知识库管理页面"""
    resp = make_response(render_template('knowledge_base.html'))
    resp.headers['Cache-Control'] = 'private, max-age=120, must-revalidate'
    return resp


@system.route('/file-manage', methods=['GET'])
def file_manage():
    resp = make_response(render_template('file_manage.html'))
    resp.headers['Cache-Control'] = 'private, max-age=120, must-revalidate'
    return resp


@system.route('/statistics', methods=['GET'])
def statistics():
    """统计分析页面"""
    return render_template('statistics.html')


def _resolve_model_usage():
    keyword_extract_model = (os.getenv('KEYWORD_EXTRACT_MODEL') or '').strip()
    keyword_fallback = (os.getenv('DASHSCOPE_MODEL') or 'qwen-turbo').strip()
    keyword_effective = keyword_extract_model or keyword_fallback
    keyword_source = 'KEYWORD_EXTRACT_MODEL' if keyword_extract_model else 'DASHSCOPE_MODEL/default'

    data_clean_model = (os.getenv('DATA_CLEAN_MODEL') or '').strip()
    data_clean_fallback = ((os.getenv('DASHSCOPE_MODEL') or os.getenv('LOCAL_RAG_CHAT_MODEL') or 'qwen-turbo') or '').strip()
    data_clean_effective = data_clean_model or data_clean_fallback
    data_clean_source = 'DATA_CLEAN_MODEL' if data_clean_model else 'DASHSCOPE_MODEL/LOCAL_RAG_CHAT_MODEL/default'

    local_rag_chat_model = (os.getenv('LOCAL_RAG_CHAT_MODEL') or '').strip()
    local_rag_chat_fallback = (os.getenv('DASHSCOPE_MODEL') or 'THUDM/GLM-4-9B-0414').strip()
    local_rag_chat_effective = local_rag_chat_model or local_rag_chat_fallback
    local_rag_chat_source = 'LOCAL_RAG_CHAT_MODEL' if local_rag_chat_model else 'DASHSCOPE_MODEL/default'
    local_rag_chat_provider = _resolve_rag_provider('chat')

    local_rag_embedding_model = (os.getenv('LOCAL_RAG_EMBEDDING_MODEL') or '').strip()
    local_rag_embedding_fallback = (os.getenv('OPENAI_EMBEDDING_MODEL') or 'BAAI/bge-m3').strip()
    local_rag_embedding_effective = local_rag_embedding_model or local_rag_embedding_fallback
    local_rag_embedding_source = 'LOCAL_RAG_EMBEDDING_MODEL' if local_rag_embedding_model else 'OPENAI_EMBEDDING_MODEL'
    local_rag_embedding_provider = _resolve_rag_provider('embedding')

    local_rag_rerank_model = (os.getenv('LOCAL_RAG_RERANK_MODEL') or '').strip()
    local_rag_rerank_fallback = local_rag_embedding_effective
    local_rag_rerank_effective = local_rag_rerank_model or local_rag_rerank_fallback
    local_rag_rerank_source = 'LOCAL_RAG_RERANK_MODEL' if local_rag_rerank_model else 'LOCAL_RAG_EMBEDDING_MODEL/OPENAI_EMBEDDING_MODEL'
    local_rag_rerank_provider = _resolve_rag_provider('embedding')

    local_rag_vlm_model = (os.getenv('LOCAL_RAG_VLM_MODEL') or '').strip()
    local_rag_vlm_fallback = local_rag_chat_effective
    local_rag_vlm_effective = local_rag_vlm_model or local_rag_vlm_fallback
    local_rag_vlm_source = 'LOCAL_RAG_VLM_MODEL' if local_rag_vlm_model else 'LOCAL_RAG_CHAT_MODEL/DASHSCOPE_MODEL/default'
    local_rag_vlm_provider = _resolve_rag_provider('chat')

    local_rag_asr_model = (os.getenv('LOCAL_RAG_ASR_MODEL') or '').strip()
    local_rag_asr_fallback = local_rag_chat_effective
    local_rag_asr_effective = local_rag_asr_model or local_rag_asr_fallback
    local_rag_asr_source = 'LOCAL_RAG_ASR_MODEL' if local_rag_asr_model else 'LOCAL_RAG_CHAT_MODEL/DASHSCOPE_MODEL/default'
    local_rag_asr_provider = _resolve_rag_provider('chat')

    local_rag_tts_model = (os.getenv('LOCAL_RAG_TTS_MODEL') or '').strip()
    local_rag_tts_fallback = local_rag_chat_effective
    local_rag_tts_effective = local_rag_tts_model or local_rag_tts_fallback
    local_rag_tts_source = 'LOCAL_RAG_TTS_MODEL' if local_rag_tts_model else 'LOCAL_RAG_CHAT_MODEL/DASHSCOPE_MODEL/default'
    local_rag_tts_provider = _resolve_rag_provider('chat')
    retrieval_mode = _normalize_retrieval_mode(os.getenv('LOCAL_RAG_RETRIEVAL_MODE'))

    return {
        'keyword_extract': {
            'label': '关键词提取',
            'configured': keyword_extract_model,
            'effective': keyword_effective,
            'source': keyword_source,
            'consumer': 'knowledge_qa_system.api.keyword_generation.generate'
        },
        'data_clean': {
            'label': '数据清洗',
            'configured': data_clean_model,
            'effective': data_clean_effective,
            'source': data_clean_source,
            'consumer': 'crawler_module.service.run_ai_cleaning'
        },
        'local_rag_chat': {
            'label': '本地RAG Chat',
            'configured': local_rag_chat_model,
            'effective': local_rag_chat_effective,
            'source': local_rag_chat_source,
            'provider': _provider_display_name(local_rag_chat_provider),
            'consumer': 'knowledge_qa_system.utils.local_rag_client'
        },
        'local_rag_embedding': {
            'label': '本地RAG Embedding',
            'configured': local_rag_embedding_model,
            'effective': local_rag_embedding_effective,
            'source': local_rag_embedding_source,
            'provider': _provider_display_name(local_rag_embedding_provider),
            'consumer': 'knowledge_qa_system.utils.local_rag_client'
        },
        'local_rag_rerank': {
            'label': '本地RAG Rerank',
            'configured': local_rag_rerank_model,
            'effective': local_rag_rerank_effective,
            'source': local_rag_rerank_source,
            'provider': _provider_display_name(local_rag_rerank_provider),
            'consumer': 'knowledge_qa_system.utils.local_rag_client'
        },
        'local_rag_vlm': {
            'label': '本地RAG VLM',
            'configured': local_rag_vlm_model,
            'effective': local_rag_vlm_effective,
            'source': local_rag_vlm_source,
            'provider': _provider_display_name(local_rag_vlm_provider),
            'consumer': 'knowledge_qa_system.utils.local_rag_client'
        },
        'local_rag_asr': {
            'label': '本地RAG ASR',
            'configured': local_rag_asr_model,
            'effective': local_rag_asr_effective,
            'source': local_rag_asr_source,
            'provider': _provider_display_name(local_rag_asr_provider),
            'consumer': 'knowledge_qa_system.utils.local_rag_client'
        },
        'local_rag_tts': {
            'label': '本地RAG TTS',
            'configured': local_rag_tts_model,
            'effective': local_rag_tts_effective,
            'source': local_rag_tts_source,
            'provider': _provider_display_name(local_rag_tts_provider),
            'consumer': 'knowledge_qa_system.utils.local_rag_client'
        },
        'local_rag_retrieval': {
            'label': '本地RAG 检索模式',
            'configured': retrieval_mode,
            'effective': retrieval_mode,
            'source': 'LOCAL_RAG_RETRIEVAL_MODE/default',
            'provider': '-',
            'consumer': 'knowledge_qa_system.utils.local_rag_client._collect_context'
        }
    }


@system.route('/settings', methods=['GET', 'POST'])
def settings():
    """系统设置页面"""

    if request.method == 'POST':
        data = request.get_json() or {}
        keyword_extract_model = data.get('keyword_extract_model')
        data_clean_model = data.get('data_clean_model')
        local_rag_chat_model = data.get('local_rag_chat_model')
        local_rag_embedding_model = data.get('local_rag_embedding_model')
        local_rag_rerank_model = data.get('local_rag_rerank_model')
        local_rag_vlm_model = data.get('local_rag_vlm_model')
        local_rag_asr_model = data.get('local_rag_asr_model')
        local_rag_tts_model = data.get('local_rag_tts_model')
        rag_chat_provider = data.get('rag_chat_provider')
        rag_embedding_provider = data.get('rag_embedding_provider')
        local_rag_retrieval_mode = data.get('local_rag_retrieval_mode')

        try:
            env_file = find_dotenv()
            if not env_file:
                env_file = '.env'

            if keyword_extract_model is not None:
                set_key(env_file, "KEYWORD_EXTRACT_MODEL", keyword_extract_model)
                os.environ["KEYWORD_EXTRACT_MODEL"] = keyword_extract_model

            if data_clean_model is not None:
                set_key(env_file, "DATA_CLEAN_MODEL", data_clean_model)
                os.environ["DATA_CLEAN_MODEL"] = data_clean_model

            if local_rag_chat_model is not None:
                set_key(env_file, "LOCAL_RAG_CHAT_MODEL", local_rag_chat_model)
                os.environ["LOCAL_RAG_CHAT_MODEL"] = local_rag_chat_model

            if local_rag_embedding_model is not None:
                set_key(env_file, "LOCAL_RAG_EMBEDDING_MODEL", local_rag_embedding_model)
                os.environ["LOCAL_RAG_EMBEDDING_MODEL"] = local_rag_embedding_model

            if local_rag_rerank_model is not None:
                set_key(env_file, "LOCAL_RAG_RERANK_MODEL", local_rag_rerank_model)
                os.environ["LOCAL_RAG_RERANK_MODEL"] = local_rag_rerank_model

            if local_rag_vlm_model is not None:
                set_key(env_file, "LOCAL_RAG_VLM_MODEL", local_rag_vlm_model)
                os.environ["LOCAL_RAG_VLM_MODEL"] = local_rag_vlm_model

            if local_rag_asr_model is not None:
                set_key(env_file, "LOCAL_RAG_ASR_MODEL", local_rag_asr_model)
                os.environ["LOCAL_RAG_ASR_MODEL"] = local_rag_asr_model

            if local_rag_tts_model is not None:
                set_key(env_file, "LOCAL_RAG_TTS_MODEL", local_rag_tts_model)
                os.environ["LOCAL_RAG_TTS_MODEL"] = local_rag_tts_model

            if local_rag_retrieval_mode is not None:
                _set_env_value(env_file, "LOCAL_RAG_RETRIEVAL_MODE", _normalize_retrieval_mode(local_rag_retrieval_mode))

            normalized_chat_provider = _normalize_provider(rag_chat_provider)
            normalized_embedding_provider = _normalize_provider(rag_embedding_provider)

            if rag_chat_provider is not None and normalized_chat_provider:
                _set_env_value(env_file, "RAG_CHAT_PROVIDER", normalized_chat_provider)
            if rag_embedding_provider is not None and normalized_embedding_provider:
                _set_env_value(env_file, "RAG_EMBEDDING_PROVIDER", normalized_embedding_provider)

            clear_minirag_cache()
            log_event("系统设置已更新")
            return jsonify({'status': 'success', 'message': '设置保存成功'})
        except Exception as e:
            log_event(f"保存设置失败: {str(e)}", 'error')
            return jsonify({'status': 'error', 'message': f'保存失败: {str(e)}'}), 500

    return render_template('settings.html',
                           keyword_extract_model=os.getenv('KEYWORD_EXTRACT_MODEL', ''),
                           data_clean_model=os.getenv('DATA_CLEAN_MODEL', ''),
                           local_rag_chat_model=os.getenv('LOCAL_RAG_CHAT_MODEL', ''),
                           local_rag_embedding_model=os.getenv('LOCAL_RAG_EMBEDDING_MODEL', ''),
                           local_rag_rerank_model=os.getenv('LOCAL_RAG_RERANK_MODEL', ''),
                           local_rag_vlm_model=os.getenv('LOCAL_RAG_VLM_MODEL', ''),
                           local_rag_asr_model=os.getenv('LOCAL_RAG_ASR_MODEL', ''),
                           local_rag_tts_model=os.getenv('LOCAL_RAG_TTS_MODEL', ''),
                           local_rag_retrieval_mode=_normalize_retrieval_mode(os.getenv('LOCAL_RAG_RETRIEVAL_MODE')),
                           rag_chat_provider=_resolve_rag_provider('chat'),
                           rag_embedding_provider=_resolve_rag_provider('embedding'))


@system.route('/api/settings/runtime-models', methods=['GET'])
def runtime_models():
    return jsonify({'status': 'success', 'data': _resolve_model_usage()})


@system.route('/api/settings/providers', methods=['GET'])
def provider_settings():
    providers = []
    for provider in RAG_PROVIDER_CATALOG:
        pid = provider.get('id')
        runtime = _get_provider_runtime(pid)
        providers.append({
            'id': pid,
            'name': provider.get('name'),
            'tags': provider.get('tags') or [],
            'models': provider.get('models') or [],
            'default_base_url': provider.get('default_base_url') or '',
            'configured': runtime.get('configured', False),
            'api_key_masked': runtime.get('api_key_masked') or '',
            'base_url': runtime.get('base_url') or provider.get('default_base_url') or ''
        })
    return jsonify({
        'status': 'success',
        'data': {
            'catalog': providers,
            'rag_chat_provider': _resolve_rag_provider('chat'),
            'rag_embedding_provider': _resolve_rag_provider('embedding')
        }
    })


@system.route('/api/settings/provider', methods=['POST'])
def save_provider_settings():
    data = request.get_json() or {}
    provider_id = _normalize_provider(data.get('provider'))
    if not provider_id:
        return jsonify({'status': 'error', 'message': '无效的提供商'}), 400
    api_key = data.get('api_key')
    base_url = data.get('base_url')
    remove = bool(data.get('remove'))
    key_name, base_name = _provider_env_keys(provider_id)
    if not key_name or not base_name:
        return jsonify({'status': 'error', 'message': '提供商配置映射不存在'}), 400
    try:
        env_file = find_dotenv()
        if not env_file:
            env_file = '.env'
        if remove:
            _set_env_value(env_file, key_name, '')
            _set_env_value(env_file, base_name, '')
            if provider_id == 'siliconflow':
                _set_env_value(env_file, 'DASHSCOPE_API_KEY', '')
                _set_env_value(env_file, 'DASHSCOPE_BASE_URL', '')
            log_event(f"已移除提供商配置: {provider_id}")
            return jsonify({'status': 'success', 'message': '提供商配置已移除'})

        if isinstance(api_key, str):
            _set_env_value(env_file, key_name, api_key.strip())
            if provider_id == 'siliconflow':
                _set_env_value(env_file, 'DASHSCOPE_API_KEY', api_key.strip())

        if isinstance(base_url, str):
            final_base_url = base_url.strip()
            if final_base_url:
                _set_env_value(env_file, base_name, final_base_url)
                if provider_id == 'siliconflow':
                    _set_env_value(env_file, 'DASHSCOPE_BASE_URL', final_base_url)

        clear_minirag_cache()
        log_event(f"已更新提供商配置: {provider_id}")
        return jsonify({'status': 'success', 'message': '提供商配置保存成功'})
    except Exception as e:
        log_event(f"保存提供商配置失败: {str(e)}", 'error')
        return jsonify({'status': 'error', 'message': f'保存失败: {str(e)}'}), 500


@system.route('/api/logs', methods=['GET'])
def get_system_logs():
    """获取系统日志"""
    return jsonify({'status': 'success', 'data': SYSTEM_LOGS})


@system.route('/api/knowledge-base/upload', methods=['POST'])
def upload_knowledge():
    """上传知识库文件API"""
    try:
        kb_name = request.form.get('kb_name')
        if not kb_name:
            return jsonify({'status': 'error', 'message': '请输入知识库名称'}), 400
        
        kb_name = kb_name.strip()

        # 1. 检查是否已存在同名知识库
        existing_datasets = get_datasets(page=1, page_size=1000)
        dataset_id = None
        if existing_datasets.get('code') == 0:
            for ds in existing_datasets.get('data', []):
                if ds.get('name', '').strip() == kb_name:
                    dataset_id = ds.get('id')
                    break
        
        # 如果不存在，则创建新知识库
        if not dataset_id:
            try:
                dataset_id = create_dataset(kb_name)
            except Exception as e:
                return jsonify({'status': 'error', 'message': f'创建知识库失败: {str(e)}'}), 500

        if not dataset_id:
            return jsonify({'status': 'error', 'message': '创建或获取知识库失败，未能获取ID'}), 500

        uploaded_files = request.files.getlist('files')
        crawled_dirs = request.form.getlist('crawled_dirs')

        success_count = 0
        errors = []
        uploaded_doc_ids = []

        # 2. 上传用户文件
        for file in uploaded_files:
            if file.filename:
                try:
                    # 上传文件到知识库
                    upload_res = upload_file_to_dataset(dataset_id, file)
                    if upload_res.get('code') == 0:
                        success_count += 1
                        # 收集文档ID列表
                        data = upload_res.get('data', [])
                        if isinstance(data, list):
                            for d in data:
                                if 'id' in d: uploaded_doc_ids.append(d['id'])
                        elif isinstance(data, dict) and 'id' in data:
                            uploaded_doc_ids.append(data['id'])
                    else:
                        errors.append(f"文件 {file.filename} 上传失败: {upload_res.get('message')}")
                except Exception as e:
                    errors.append(f"文件 {file.filename} 上传失败: {str(e)}")

        # 3. 上传已爬取文件
        for dir_rel_path in crawled_dirs:
            full_dir_path = os.path.join(CRAWLED_DIR, dir_rel_path)
            if os.path.isdir(full_dir_path):
                for root, dirs, files in os.walk(full_dir_path):
                    for file in files:
                        if file.lower().endswith(('.pdf', '.doc', '.docx', '.txt', '.md')):
                            file_path = os.path.join(root, file)
                            try:
                                upload_res = upload_local_file_to_dataset(dataset_id, file_path)
                                if upload_res.get('code') == 0:
                                    success_count += 1
                                    data = upload_res.get('data', [])
                                    if isinstance(data, list):
                                        for d in data:
                                            if 'id' in d: uploaded_doc_ids.append(d['id'])
                                    elif isinstance(data, dict) and 'id' in data:
                                        uploaded_doc_ids.append(data['id'])
                                else:
                                    errors.append(f"文件 {file} 上传失败: {upload_res.get('message')}")
                            except Exception as e:
                                errors.append(f"文件 {file} 上传失败: {str(e)}")

        if success_count == 0 and errors:
            return jsonify({'status': 'error', 'message': '上传失败', 'errors': errors}), 500

        msg = f'成功上传 {success_count} 个文件到知识库 "{kb_name}"'
        msg += '，请在知识库界面手动开始分块解析'
        _record_kb_event(
            'upload',
            dataset_id,
            kb_name,
            {
                'success_count': success_count,
                'errors': len(errors),
                'doc_ids': uploaded_doc_ids
            },
            create_version=True
        )
        _invalidate_knowledge_cache(dataset_id)
        _invalidate_files_cache()
        return jsonify({
            'status': 'success',
            'message': msg,
            'data': {'dataset_id': dataset_id, 'errors': errors, 'uploaded_doc_ids': uploaded_doc_ids}
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500





@system.route('/api/knowledge-base/list', methods=['GET'])
def list_knowledge_bases():
    """获取知识库列表API"""
    cache_key = 'kb:list:v1'
    cached_payload = _cache_get_json(cache_key)
    if cached_payload is not None:
        return _cache_response(cached_payload, API_CACHE_TTL_KB_LIST, True)
    result = get_datasets()
    if result.get('code') == 0:
        datasets = result.get('data', [])
        # 转换格式以适配前端
        kb_list = []
        for ds in datasets:
            # Format create_time from timestamp if needed
            create_time_str = ""
            if ds.get('create_time'):
                import datetime
                dt = datetime.datetime.fromtimestamp(ds.get('create_time') / 1000.0)
                create_time_str = dt.strftime('%Y-%m-%d %H:%M:%S')
            elif ds.get('create_date'):
                create_time_str = ds.get('create_date')

            # Fetch detailed document statistics for accurate parsed count
            doc_stats = {'parsed': 0, 'failed': 0, 'running': 0, 'total': 0, 'chunk_done': 0, 'chunk_total': 0}
            try:
                # Fetch all documents (assuming < 10000 for now, otherwise need pagination)
                docs_res = get_dataset_documents(ds.get('id'), page=1, page_size=10000)
                if docs_res.get('code') == 0:
                    docs = docs_res.get('data', {}).get('docs', [])
                    doc_stats['total'] = len(docs)
                    doc_stats['parsed'] = sum(1 for d in docs if _is_doc_parsed(d))
                    doc_stats['failed'] = sum(1 for d in docs if str(d.get('run') or d.get('run_status') or '').upper() == 'FAILED')
                    doc_stats['running'] = sum(1 for d in docs if str(d.get('run') or d.get('run_status') or '').upper() in ('RUNNING', 'PROCESSING'))
                    doc_stats['chunk_done'] = sum(max(0, int(d.get('chunk_done') or 0)) for d in docs)
                    doc_stats['chunk_total'] = sum(max(0, int(d.get('chunk_total') or d.get('chunk_count') or 0)) for d in docs)
            except Exception as e:
                print(f"Error fetching docs for {ds.get('name')}: {e}")
                # Fallback to dataset fields if fetch fails
                doc_stats['total'] = ds.get('document_count', 0)
                doc_stats['parsed'] = 0
                doc_stats['failed'] = 0
                doc_stats['running'] = 0
                doc_stats['chunk_done'] = 0
                doc_stats['chunk_total'] = 0

            kb_list.append({
                'id': ds.get('id'),
                'name': ds.get('name'),
                'document_count': doc_stats['total'],
                'parsed_doc_count': doc_stats['parsed'],
                'failed_doc_count': doc_stats['failed'],
                'running_doc_count': doc_stats['running'],
                'chunk_done_count': doc_stats['chunk_done'],
                'chunk_total_count': doc_stats['chunk_total'],
                'parse_status': ds.get('status', '0'),
                'create_time': create_time_str,
            })
        payload = {'status': 'success', 'data': kb_list}
        _cache_set_json(cache_key, payload, API_CACHE_TTL_KB_LIST)
        return _cache_response(payload, API_CACHE_TTL_KB_LIST, False)
    else:
        return jsonify({'status': 'error', 'message': result.get('message', '获取失败')}), 500


@system.route('/api/knowledge-base/<kb_id>/documents', methods=['GET'])
def list_knowledge_base_docs(kb_id):
    """获取知识库文档列表"""
    page = request.args.get('page', 1, type=int)
    page_size = request.args.get('page_size', 1000, type=int)
    cache_key = _kb_docs_cache_key(kb_id, page, page_size)
    cached_payload = _cache_get_json(cache_key)
    if cached_payload is not None:
        return _cache_response(cached_payload, API_CACHE_TTL_KB_DOCS, True)
    res = get_dataset_documents(kb_id, page=page, page_size=page_size)
    if res.get('code') == 0:
        payload = {'status': 'success', 'data': res.get('data', {})}
        _cache_set_json(cache_key, payload, API_CACHE_TTL_KB_DOCS)
        return _cache_response(payload, API_CACHE_TTL_KB_DOCS, False)
    else:
        return jsonify({'status': 'error', 'message': res.get('message', '获取文档失败')}), 500


@system.route('/api/knowledge-base/<kb_id>/documents/enable', methods=['POST'])
def enable_knowledge_base_docs(kb_id):
    data = request.get_json(silent=True) or {}
    doc_ids = data.get('doc_ids') if isinstance(data.get('doc_ids'), list) else []
    if not doc_ids:
        return jsonify({'status': 'error', 'message': '请选择文档'}), 400
    res = enable_dataset_document(kb_id, doc_ids)
    if res.get('code') == 0:
        _invalidate_knowledge_cache(kb_id)
        return jsonify({'status': 'success', 'message': res.get('message', '启用成功')})
    return jsonify({'status': 'error', 'message': res.get('message', '启用失败')}), 400


@system.route('/api/knowledge-base/<kb_id>/documents/disable', methods=['POST'])
def disable_knowledge_base_docs(kb_id):
    data = request.get_json(silent=True) or {}
    doc_ids = data.get('doc_ids') if isinstance(data.get('doc_ids'), list) else []
    if not doc_ids:
        return jsonify({'status': 'error', 'message': '请选择文档'}), 400
    res = disable_dataset_document(kb_id, doc_ids)
    if res.get('code') == 0:
        _invalidate_knowledge_cache(kb_id)
        return jsonify({'status': 'success', 'message': res.get('message', '禁用成功')})
    return jsonify({'status': 'error', 'message': res.get('message', '禁用失败')}), 400


@system.route('/api/knowledge-base/<kb_id>/documents/delete', methods=['POST'])
def delete_knowledge_base_docs_by_ids(kb_id):
    data = request.get_json(silent=True) or {}
    doc_ids = data.get('doc_ids') if isinstance(data.get('doc_ids'), list) else []
    if not doc_ids:
        return jsonify({'status': 'error', 'message': '请选择文档'}), 400
    res = delete_dataset_documents_by_ids(kb_id, doc_ids)
    if res.get('code') == 0:
        ds = _find_dataset(kb_id) or {}
        _record_kb_event(
            'delete_documents',
            kb_id,
            ds.get('name') or '',
            {'doc_count': len(doc_ids), 'doc_ids': doc_ids},
            create_version=True
        )
        _invalidate_knowledge_cache(kb_id)
        return jsonify({'status': 'success', 'message': res.get('message', '删除成功')})
    return jsonify({'status': 'error', 'message': res.get('message', '删除失败')}), 400


@system.route('/api/knowledge-base/<kb_id>/documents/<doc_id>/preview', methods=['GET'])
def preview_knowledge_base_document(kb_id, doc_id):
    docs_res = get_dataset_documents(kb_id, page=1, page_size=10000)
    if docs_res.get('code') != 0:
        return jsonify({'status': 'error', 'message': '知识库不存在或读取失败'}), 404
    docs = docs_res.get('data', {}).get('docs', [])
    target_doc = next((d for d in docs if str(d.get('id')) == str(doc_id)), None)
    if not target_doc:
        return jsonify({'status': 'error', 'message': '文档不存在'}), 404
    full_path = os.path.abspath(target_doc.get('path') or '')
    if not full_path or not os.path.exists(full_path) or os.path.isdir(full_path):
        return jsonify({'status': 'error', 'message': '文档文件不存在'}), 404
    if os.path.splitext(full_path)[1].lower() != '.pdf':
        return jsonify({'status': 'error', 'message': '仅支持PDF预览'}), 400
    response = send_file(full_path, as_attachment=False, mimetype='application/pdf')
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response


@system.route('/api/knowledge-base/<kb_id>/parse', methods=['POST'])
def parse_knowledge_base_api(kb_id):
    """解析知识库文档 (全部或指定)"""
    data = request.json or {}
    specific_doc_ids = data.get('doc_ids', []) if isinstance(data, dict) else []
    force_restart = bool(data.get('force_restart')) if isinstance(data, dict) else False
    docs_res = get_dataset_documents(kb_id, page=1, page_size=10000)
    if docs_res.get('code') != 0:
        return jsonify({'status': 'error', 'message': f"获取文档失败: {docs_res.get('message')}"}), 500
    docs = docs_res.get('data', {}).get('docs', [])
    if not docs:
        return jsonify({'status': 'error', 'message': '知识库中没有文档'}), 400
    doc_map = {str(d.get('id')): d for d in docs if d.get('id')}

    if specific_doc_ids:
        requested_ids = [str(x) for x in specific_doc_ids if x]
        requested_ids = list(dict.fromkeys(requested_ids))
        doc_ids = [x for x in requested_ids if x in doc_map]
        if not doc_ids:
            return jsonify({'status': 'error', 'message': '未找到可解析文档'}), 400
    else:
        doc_ids = [str(d.get('id')) for d in docs if d.get('id')]

    active_task = _find_active_parse_task(kb_id)
    if active_task:
        active_task = _get_task_progress(active_task.get('task_id')) or active_task
        active_state = str(active_task.get('state') or '')
        if force_restart and specific_doc_ids and active_state in ('queued', 'running'):
            now_ms = int(time.time() * 1000)
            try:
                force_restart_stale_ms = max(3000, int(os.getenv('PARSE_TASK_FORCE_RESTART_STALE_MS') or '5000'))
            except Exception:
                force_restart_stale_ms = 5000
            active_last_progress_at = int(active_task.get('last_progress_at') or active_task.get('started_at') or active_task.get('created_at') or now_ms)
            if now_ms - active_last_progress_at >= force_restart_stale_ms:
                with PARSE_TASK_LOCK:
                    old_task = PARSE_TASKS.get(active_task.get('task_id'))
                    if old_task and str(old_task.get('state') or '') in ('queued', 'running'):
                        old_task['state'] = 'failed'
                        old_task['message'] = '任务长时间无进度，已被重试任务替换'
                        old_task['finished_at'] = now_ms
                        PARSE_TASKS[active_task.get('task_id')] = old_task
            else:
                return jsonify({
                    'status': 'success',
                    'message': '已有解析任务进行中，请稍后重试',
                    'data': {'task_id': active_task.get('task_id'), 'total': int(active_task.get('total') or 0), 'state': active_task.get('state')}
                })
        else:
            return jsonify({
                'status': 'success',
                'message': '已有解析任务进行中，已切换到当前任务进度',
                'data': {'task_id': active_task.get('task_id'), 'total': int(active_task.get('total') or 0), 'state': active_task.get('state')}
            })

    task = _start_parse_task(kb_id, doc_ids)
    ds = _find_dataset(kb_id) or {}
    _record_kb_event(
        'parse_start',
        kb_id,
        ds.get('name') or '',
        {'doc_count': len(doc_ids), 'task_id': task['task_id']},
        create_version=False
    )
    _invalidate_knowledge_cache(kb_id)
    return jsonify({
        'status': 'success',
        'message': f"已开始解析 {len(doc_ids)} 个文档",
        'data': {'task_id': task['task_id'], 'total': len(doc_ids)}
    })


@system.route('/api/knowledge-base/<kb_id>/parse/<task_id>/progress', methods=['GET'])
def parse_knowledge_base_progress_api(kb_id, task_id):
    task = _get_task_progress(task_id)
    if not task or str(task.get('kb_id')) != str(kb_id):
        return jsonify({'status': 'error', 'message': '任务不存在'}), 404
    return jsonify({'status': 'success', 'data': task})


@system.route('/api/knowledge-base/<kb_id>/parse/schedule', methods=['GET'])
def get_parse_schedule_api(kb_id):
    with PARSE_SCHEDULE_LOCK:
        schedule = _schedule_public_view(PARSE_SCHEDULES.get(str(kb_id)))
    if not schedule:
        return jsonify({'status': 'success', 'data': {'kb_id': str(kb_id), 'enabled': False, 'interval_minutes': 1, 'batch_size': 4}})
    return jsonify({'status': 'success', 'data': schedule})


@system.route('/api/knowledge-base/<kb_id>/parse/schedule', methods=['POST'])
def set_parse_schedule_api(kb_id):
    payload = request.get_json(silent=True) or {}
    enabled = bool(payload.get('enabled', True))
    if not enabled:
        schedule = _disable_parse_schedule(kb_id)
        return jsonify({'status': 'success', 'message': '已停止定时解析', 'data': _schedule_public_view(schedule)})
    interval_seconds = _normalize_schedule_interval_minutes(payload.get('interval_minutes', 1))
    batch_size = _normalize_schedule_batch_size(payload.get('batch_size', 4))
    schedule = _enable_parse_schedule(kb_id, interval_seconds, batch_size)
    return jsonify({'status': 'success', 'message': f'定时解析已启用：每 {round(interval_seconds / 60.0, 2)} 分钟解析 {batch_size} 篇', 'data': _schedule_public_view(schedule)})


@system.route('/api/knowledge-base/<kb_id>/parse/schedule', methods=['DELETE'])
def stop_parse_schedule_api(kb_id):
    schedule = _disable_parse_schedule(kb_id)
    return jsonify({'status': 'success', 'message': '已停止定时解析', 'data': _schedule_public_view(schedule)})


@system.route('/api/knowledge-base/<kb_id>', methods=['DELETE'])
def delete_knowledge_base_api(kb_id):
    """删除知识库"""
    ds = _find_dataset(kb_id) or {}
    kb_name = ds.get('name') or ''
    _record_kb_event(
        'delete_before',
        kb_id,
        kb_name,
        {'message': '删除知识库前自动创建版本快照'},
        create_version=True
    )
    result = delete_dataset(kb_id, force=True)
    if result.get('code') == 0:
        _disable_parse_schedule(kb_id)
        _record_kb_event(
            'delete',
            kb_id,
            kb_name,
            {'message': '知识库已删除'},
            create_version=False
        )
        _invalidate_knowledge_cache(kb_id)
        return jsonify({'status': 'success', 'message': '删除成功'})
    else:
        return jsonify({'status': 'error', 'message': result.get('message', '删除失败')}), 500


@system.route('/api/knowledge-base/<kb_id>/rename', methods=['POST'])
def rename_knowledge_base_api(kb_id):
    data = request.get_json() or {}
    new_name = (data.get('name') or '').strip()
    if not new_name:
        return jsonify({'status': 'error', 'message': '请输入新的知识库名称'}), 400

    existing_datasets = get_datasets(page=1, page_size=1000)
    if existing_datasets.get('code') == 0:
        for ds in existing_datasets.get('data', []):
            if ds.get('id') != kb_id and (ds.get('name') or '').strip() == new_name:
                return jsonify({'status': 'error', 'message': '知识库名称已存在'}), 400

    origin_name = (_find_dataset(kb_id) or {}).get('name') or ''
    result = update_dataset(kb_id, {'name': new_name})
    if result.get('code') == 0:
        _record_kb_event(
            'rename',
            kb_id,
            new_name,
            {'from': origin_name, 'to': new_name},
            create_version=True
        )
        _invalidate_knowledge_cache(kb_id)
        return jsonify({'status': 'success', 'message': '重命名成功'})
    return jsonify({'status': 'error', 'message': result.get('message', '重命名失败')}), 500


@system.route('/api/knowledge-base/batch/delete', methods=['POST'])
def delete_knowledge_base_batch_api():
    payload = request.get_json(silent=True) or {}
    kb_ids = payload.get('kb_ids') if isinstance(payload.get('kb_ids'), list) else []
    kb_ids = [str(x).strip() for x in kb_ids if str(x).strip()]
    if not kb_ids:
        return jsonify({'status': 'error', 'message': '请选择知识库'}), 400
    name_map = {str(one.get('id')): str(one.get('name') or '') for one in _all_datasets()}
    success_ids = []
    failed = []
    for kb_id in kb_ids:
        kb_name = name_map.get(kb_id) or ''
        _record_kb_event(
            'delete_before',
            kb_id,
            kb_name,
            {'source': 'batch_delete'},
            create_version=True
        )
        res = delete_dataset(kb_id, force=True)
        if res.get('code') == 0:
            _disable_parse_schedule(kb_id)
            success_ids.append(kb_id)
            _record_kb_event(
                'delete',
                kb_id,
                kb_name,
                {'source': 'batch_delete'},
                create_version=False
            )
        else:
            failed.append({'kb_id': kb_id, 'message': res.get('message') or '删除失败'})
    if success_ids:
        _invalidate_knowledge_cache()
    if failed and not success_ids:
        return jsonify({'status': 'error', 'message': '批量删除失败', 'data': {'failed': failed}}), 500
    msg = f'已删除 {len(success_ids)} 个知识库'
    if failed:
        msg += f'，{len(failed)} 个失败'
    return jsonify({
        'status': 'success' if success_ids else 'error',
        'message': msg,
        'data': {'success_ids': success_ids, 'failed': failed}
    })


@system.route('/api/knowledge-base/batch/upload', methods=['POST'])
def upload_knowledge_batch_api():
    kb_ids = [str(x).strip() for x in request.form.getlist('kb_ids') if str(x).strip()]
    if not kb_ids:
        return jsonify({'status': 'error', 'message': '请选择目标知识库'}), 400
    uploaded_files = request.files.getlist('files')
    crawled_dirs = request.form.getlist('crawled_dirs')
    if not uploaded_files and not crawled_dirs:
        return jsonify({'status': 'error', 'message': '请至少选择一个目录或上传一个文件'}), 400
    file_buffers = []
    for one in uploaded_files:
        if one and one.filename:
            file_buffers.append((one.filename, one.read()))
    if not file_buffers and not crawled_dirs:
        return jsonify({'status': 'error', 'message': '未读取到有效上传文件'}), 400
    dataset_map = {str(one.get('id')): one for one in _all_datasets()}
    summary = []
    total_success = 0
    total_docs = 0
    for kb_id in kb_ids:
        ds = dataset_map.get(kb_id)
        if not ds:
            summary.append({'kb_id': kb_id, 'kb_name': '', 'uploaded': 0, 'doc_ids': [], 'errors': ['知识库不存在']})
            continue
        kb_name = str(ds.get('name') or '')
        kb_errors = []
        doc_ids = []
        success_count = 0
        for filename, content in file_buffers:
            try:
                upload_res = upload_file_to_dataset(kb_id, _MemoryUploadFile(filename, content))
                if upload_res.get('code') == 0:
                    success_count += 1
                    data = upload_res.get('data', [])
                    if isinstance(data, list):
                        doc_ids.extend([d.get('id') for d in data if isinstance(d, dict) and d.get('id')])
                    elif isinstance(data, dict) and data.get('id'):
                        doc_ids.append(data.get('id'))
                else:
                    kb_errors.append(f'{filename}: {upload_res.get("message") or "上传失败"}')
            except Exception as e:
                kb_errors.append(f'{filename}: {e}')
        for rel_path in crawled_dirs:
            full_dir_path = os.path.join(CRAWLED_DIR, rel_path)
            if not os.path.isdir(full_dir_path):
                kb_errors.append(f'{rel_path}: 目录不存在')
                continue
            for root, _, files in os.walk(full_dir_path):
                for name in files:
                    if not _allowed_kb_file(name):
                        continue
                    full_path = os.path.join(root, name)
                    try:
                        upload_res = upload_local_file_to_dataset(kb_id, full_path)
                        if upload_res.get('code') == 0:
                            success_count += 1
                            data = upload_res.get('data', [])
                            if isinstance(data, list):
                                doc_ids.extend([d.get('id') for d in data if isinstance(d, dict) and d.get('id')])
                            elif isinstance(data, dict) and data.get('id'):
                                doc_ids.append(data.get('id'))
                        else:
                            kb_errors.append(f'{name}: {upload_res.get("message") or "上传失败"}')
                    except Exception as e:
                        kb_errors.append(f'{name}: {e}')
        doc_ids = [str(x) for x in doc_ids if x]
        if success_count > 0:
            total_success += success_count
            total_docs += len(doc_ids)
            _record_kb_event(
                'batch_upload',
                kb_id,
                kb_name,
                {'success_count': success_count, 'doc_count': len(doc_ids), 'errors': len(kb_errors)},
                create_version=True
            )
        summary.append({
            'kb_id': kb_id,
            'kb_name': kb_name,
            'uploaded': success_count,
            'doc_ids': doc_ids,
            'errors': kb_errors
        })
    if total_success > 0:
        _invalidate_knowledge_cache()
        _invalidate_files_cache()
    return jsonify({
        'status': 'success' if total_success > 0 else 'error',
        'message': f'批量上传完成，成功上传 {total_success} 个文件',
        'data': {'total_uploaded': total_success, 'total_doc_ids': total_docs, 'items': summary}
    })


@system.route('/api/knowledge-base/<kb_id>/export', methods=['GET'])
def export_knowledge_base_api(kb_id):
    ds = _find_dataset(kb_id)
    if not ds:
        return jsonify({'status': 'error', 'message': '知识库不存在'}), 404
    snapshot = _dataset_snapshot_payload(kb_id)
    snapshot['export_time'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('manifest.json', json.dumps(snapshot, ensure_ascii=False, indent=2))
        _write_dataset_dir_to_zip(zf, kb_id, 'dataset')
    memory.seek(0)
    kb_name = ds.get('name') or str(kb_id)
    safe_name = _safe_name(kb_name)
    _record_kb_event('export', kb_id, kb_name, {'doc_count': snapshot.get('doc_count') or 0}, create_version=False)
    return send_file(
        memory,
        as_attachment=True,
        download_name=f'{safe_name}_export_{datetime.datetime.now().strftime("%Y%m%d%H%M%S")}.zip',
        mimetype='application/zip'
    )


@system.route('/api/knowledge-base/batch/export', methods=['POST'])
def export_knowledge_base_batch_api():
    payload = request.get_json(silent=True) or {}
    kb_ids = payload.get('kb_ids') if isinstance(payload.get('kb_ids'), list) else []
    kb_ids = [str(x).strip() for x in kb_ids if str(x).strip()]
    if not kb_ids:
        return jsonify({'status': 'error', 'message': '请选择知识库'}), 400
    dataset_map = {str(one.get('id')): one for one in _all_datasets()}
    memory = io.BytesIO()
    exported = 0
    with zipfile.ZipFile(memory, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for kb_id in kb_ids:
            ds = dataset_map.get(kb_id)
            if not ds:
                continue
            kb_name = str(ds.get('name') or kb_id)
            prefix = f'knowledge_bases/{_safe_name(kb_name)}_{kb_id}'
            snapshot = _dataset_snapshot_payload(kb_id)
            snapshot['export_time'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            zf.writestr(f'{prefix}/manifest.json', json.dumps(snapshot, ensure_ascii=False, indent=2))
            _write_dataset_dir_to_zip(zf, kb_id, f'{prefix}/dataset')
            exported += 1
            _record_kb_event('export', kb_id, kb_name, {'source': 'batch_export'}, create_version=False)
    if exported <= 0:
        return jsonify({'status': 'error', 'message': '无可导出的知识库'}), 400
    memory.seek(0)
    return send_file(
        memory,
        as_attachment=True,
        download_name=f'knowledge_bases_export_{datetime.datetime.now().strftime("%Y%m%d%H%M%S")}.zip',
        mimetype='application/zip'
    )


@system.route('/api/knowledge-base/import', methods=['POST'])
def import_knowledge_base_api():
    import_file = request.files.get('file')
    if not import_file or not import_file.filename:
        return jsonify({'status': 'error', 'message': '请上传导入文件'}), 400
    kb_name_from_form = (request.form.get('kb_name') or '').strip()
    raw_bytes = import_file.read()
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'import.zip')
            with open(zip_path, 'wb') as f:
                f.write(raw_bytes)
            with zipfile.ZipFile(zip_path, 'r') as zf:
                zf.extractall(tmp_dir)
            manifest = _load_json_file(os.path.join(tmp_dir, 'manifest.json'), {})
            source_name = kb_name_from_form or str(manifest.get('kb_name') or manifest.get('dataset', {}).get('name') or '')
            target_name = _resolve_unique_kb_name(source_name or '导入知识库')
            new_kb_id = create_dataset(target_name)
            file_candidates = []
            dataset_files_dir = os.path.join(tmp_dir, 'dataset', 'files')
            if os.path.isdir(dataset_files_dir):
                file_candidates.extend(_collect_importable_files(dataset_files_dir))
            if not file_candidates:
                file_candidates.extend(_collect_importable_files(tmp_dir))
            file_candidates = [x for x in file_candidates if os.path.isfile(x)]
            uploaded_doc_ids = []
            errors = []
            success_count = 0
            for path in file_candidates:
                try:
                    upload_res = upload_local_file_to_dataset(new_kb_id, path)
                    if upload_res.get('code') == 0:
                        success_count += 1
                        data = upload_res.get('data', [])
                        if isinstance(data, list):
                            uploaded_doc_ids.extend([d.get('id') for d in data if isinstance(d, dict) and d.get('id')])
                        elif isinstance(data, dict) and data.get('id'):
                            uploaded_doc_ids.append(data.get('id'))
                    else:
                        errors.append(f'{os.path.basename(path)}: {upload_res.get("message") or "上传失败"}')
                except Exception as e:
                    errors.append(f'{os.path.basename(path)}: {e}')
            _record_kb_event(
                'import',
                new_kb_id,
                target_name,
                {'success_count': success_count, 'errors': len(errors)},
                create_version=True
            )
            _invalidate_knowledge_cache()
            return jsonify({
                'status': 'success',
                'message': f'导入完成，创建知识库「{target_name}」，成功导入 {success_count} 个文件',
                'data': {'kb_id': new_kb_id, 'kb_name': target_name, 'uploaded_doc_ids': uploaded_doc_ids, 'errors': errors}
            })
    except zipfile.BadZipFile:
        return jsonify({'status': 'error', 'message': '导入文件格式错误，仅支持zip'}), 400
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@system.route('/api/knowledge-base/<kb_id>/versions', methods=['GET'])
def list_knowledge_base_versions_api(kb_id):
    limit = request.args.get('limit', 50, type=int)
    rows = _list_kb_versions(kb_id, limit=limit)
    return jsonify({'status': 'success', 'data': rows})


@system.route('/api/knowledge-base/<kb_id>/versions', methods=['POST'])
def create_knowledge_base_version_api(kb_id):
    ds = _find_dataset(kb_id)
    if not ds:
        return jsonify({'status': 'error', 'message': '知识库不存在'}), 404
    payload = request.get_json(silent=True) or {}
    label = str(payload.get('label') or '').strip()
    extra = {'label': label} if label else {}
    version_id = _create_kb_version(kb_id, 'manual', extra)
    _record_kb_event('manual_version', kb_id, ds.get('name') or '', {'version_id': version_id, 'label': label}, create_version=False)
    return jsonify({'status': 'success', 'message': '版本快照创建成功', 'data': {'version_id': version_id}})


@system.route('/api/knowledge-base/<kb_id>/history', methods=['GET'])
def list_knowledge_base_history_api(kb_id):
    limit = max(1, request.args.get('limit', 100, type=int))
    rows = _load_kb_history()
    filtered = [x for x in rows if str(x.get('kb_id') or '') == str(kb_id)]
    return jsonify({'status': 'success', 'data': filtered[:limit]})


@system.route('/api/knowledge-base/crawled-files', methods=['GET'])
def get_crawled_files():
    """获取已爬取的论文文件列表API"""
    cache_key = 'kb:crawled-files:v1'
    cached_payload = _cache_get_json(cache_key)
    if cached_payload is not None:
        return _cache_response(cached_payload, API_CACHE_TTL_CRAWLED_FILES, True)
    try:
        # 获取所有包含PDF文件的目录及其上一级目录
        crawled_dirs = []

        # 遍历所有目录和子目录
        for root, dirs, files in os.walk(CRAWLED_DIR):
            # 只处理包含PDF文件的目录
            pdf_files = [file for file in files if
                         os.path.splitext(file)[1].lower() in ['.pdf', '.doc', '.docx', '.txt']]
            if pdf_files and root != CRAWLED_DIR:
                # 获取相对路径（相对于CRAWLED_DIR）
                rel_path = os.path.relpath(root, CRAWLED_DIR)
                # 分割路径，获取上一级目录和当前目录
                path_parts = rel_path.split(os.sep)
                if len(path_parts) >= 2:
                    parent_dir = path_parts[-2]
                    current_dir = path_parts[-1]
                else:
                    parent_dir = ""
                    current_dir = path_parts[-1]
                # 添加目录信息
                crawled_dirs.append({
                    'parent_dir': parent_dir,
                    'name': current_dir,
                    'path': rel_path,
                    'file_count': len(pdf_files)
                })

        payload = {
            'status': 'success',
            'data': crawled_dirs
        }
        _cache_set_json(cache_key, payload, API_CACHE_TTL_CRAWLED_FILES)
        return _cache_response(payload, API_CACHE_TTL_CRAWLED_FILES, False)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@system.route('/api/knowledge-bases', methods=['GET'])
def list_knowledge_bases_rest_api():
    return list_knowledge_bases()


@system.route('/api/knowledge-bases', methods=['POST'])
def create_knowledge_base_rest_api():
    return upload_knowledge()


@system.route('/api/knowledge-bases/import', methods=['POST'])
def import_knowledge_base_rest_api():
    return import_knowledge_base_api()


@system.route('/api/knowledge-bases/crawled-files', methods=['GET'])
def list_crawled_files_rest_api():
    return get_crawled_files()


@system.route('/api/knowledge-bases/batch-upload', methods=['POST'])
def batch_upload_knowledge_bases_rest_api():
    return upload_knowledge_batch_api()


@system.route('/api/knowledge-bases', methods=['DELETE'])
def batch_delete_knowledge_bases_rest_api():
    return delete_knowledge_base_batch_api()


@system.route('/api/knowledge-bases/batch-export', methods=['POST'])
def batch_export_knowledge_bases_rest_api():
    return export_knowledge_base_batch_api()


@system.route('/api/knowledge-bases/<kb_id>', methods=['PATCH'])
def rename_knowledge_base_rest_api(kb_id):
    return rename_knowledge_base_api(kb_id)


@system.route('/api/knowledge-bases/<kb_id>', methods=['DELETE'])
def delete_knowledge_base_rest_api(kb_id):
    return delete_knowledge_base_api(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/export', methods=['GET'])
def export_knowledge_base_rest_api(kb_id):
    return export_knowledge_base_api(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/documents', methods=['GET'])
def list_knowledge_base_docs_rest_api(kb_id):
    return list_knowledge_base_docs(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/documents/status', methods=['PATCH'])
def update_knowledge_base_docs_status_rest_api(kb_id):
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get('enabled'))
    if enabled:
        return enable_knowledge_base_docs(kb_id)
    return disable_knowledge_base_docs(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/documents', methods=['DELETE'])
def delete_knowledge_base_docs_rest_api(kb_id):
    return delete_knowledge_base_docs_by_ids(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/documents/<doc_id>/preview', methods=['GET'])
def preview_knowledge_base_document_rest_api(kb_id, doc_id):
    return preview_knowledge_base_document(kb_id, doc_id)


@system.route('/api/knowledge-bases/<kb_id>/parsing-tasks', methods=['POST'])
def parse_knowledge_base_rest_api(kb_id):
    return parse_knowledge_base_api(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/parsing-tasks/<task_id>', methods=['GET'])
def parse_knowledge_base_progress_rest_api(kb_id, task_id):
    return parse_knowledge_base_progress_api(kb_id, task_id)


@system.route('/api/knowledge-bases/<kb_id>/parsing-schedule', methods=['GET'])
def get_parse_schedule_rest_api(kb_id):
    return get_parse_schedule_api(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/parsing-schedule', methods=['POST'])
def set_parse_schedule_rest_api(kb_id):
    return set_parse_schedule_api(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/parsing-schedule', methods=['DELETE'])
def stop_parse_schedule_rest_api(kb_id):
    return stop_parse_schedule_api(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/versions', methods=['GET'])
def list_knowledge_base_versions_rest_api(kb_id):
    return list_knowledge_base_versions_api(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/versions', methods=['POST'])
def create_knowledge_base_version_rest_api(kb_id):
    return create_knowledge_base_version_api(kb_id)


@system.route('/api/knowledge-bases/<kb_id>/history', methods=['GET'])
def list_knowledge_base_history_rest_api(kb_id):
    return list_knowledge_base_history_api(kb_id)


def resolve_crawled_path(rel_path):
    if not rel_path:
        return None, None
    rel_path = rel_path.strip()
    norm = os.path.normpath(rel_path).replace("\\", os.sep)
    norm = norm.lstrip(os.sep)
    base = os.path.abspath(CRAWLED_DIR)
    full = os.path.abspath(os.path.join(base, norm))
    try:
        common = os.path.commonpath([base, full])
    except ValueError:
        return None, None
    if os.path.normcase(common) != os.path.normcase(base):
        return None, None
    return norm, full


def get_dir_size(path):
    total = 0
    for root, dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


@system.route('/api/files/list', methods=['GET'])
def list_files():
    os.makedirs(CRAWLED_DIR, exist_ok=True)
    cache_key = 'files:list:v1'
    cached_payload = _cache_get_json(cache_key)
    if cached_payload is not None:
        return _cache_response(cached_payload, API_CACHE_TTL_FILES_LIST, True)
    items = []
    allowed_ext = {'.pdf', '.doc', '.docx', '.txt', '.md'}
    top_dir_stats = {}
    try:
        with os.scandir(CRAWLED_DIR) as entries:
            for entry in entries:
                if not entry.is_dir():
                    continue
                try:
                    dir_mtime = int(entry.stat().st_mtime * 1000)
                except OSError:
                    dir_mtime = 0
                top_dir_stats[entry.name] = {'size': 0, 'mtime': dir_mtime}
    except OSError:
        top_dir_stats = {}

    scan_deadline = time.monotonic() + 4.0
    scan_limited = False
    scanned_files = 0
    for root, dirs, files in os.walk(CRAWLED_DIR):
        if time.monotonic() >= scan_deadline:
            scan_limited = True
            break
        for filename in files:
            scanned_files += 1
            if scanned_files > 50000 or time.monotonic() >= scan_deadline:
                scan_limited = True
                break
            full_path = os.path.join(root, filename)
            rel_path = os.path.relpath(full_path, CRAWLED_DIR)
            rel_parts = rel_path.split(os.sep)
            top_dir = rel_parts[0] if len(rel_parts) > 1 else '未分类'
            try:
                size = os.path.getsize(full_path)
            except OSError:
                size = 0
            if top_dir in top_dir_stats:
                top_dir_stats[top_dir]['size'] += size
            ext = os.path.splitext(filename)[1].lower()
            if ext not in allowed_ext:
                continue
            try:
                mtime = int(os.path.getmtime(full_path) * 1000)
            except OSError:
                mtime = 0
            items.append({
                'name': filename,
                'path': rel_path,
                'is_dir': False,
                'size': size,
                'mtime': mtime,
                'top_dir': top_dir,
                'ext': ext,
                'is_virtual_dir': False
            })
        if scan_limited:
            break

    for dirname, stats in top_dir_stats.items():
        items.append({
            'name': dirname,
            'path': dirname,
            'is_dir': True,
            'size': int(stats.get('size') or 0),
            'mtime': int(stats.get('mtime') or 0),
            'top_dir': dirname,
            'ext': '',
            'is_virtual_dir': True
        })
    items.sort(key=lambda x: (x.get('top_dir', ''), -x.get('mtime', 0), x.get('name', '')))
    payload = {'status': 'success', 'data': items, 'scan_limited': scan_limited}
    _cache_set_json(cache_key, payload, API_CACHE_TTL_FILES_LIST)
    return _cache_response(payload, API_CACHE_TTL_FILES_LIST, False)


@system.route('/api/files/upload', methods=['POST'])
def upload_files():
    os.makedirs(CRAWLED_DIR, exist_ok=True)
    files = request.files.getlist('files')
    if not files:
        return jsonify({'status': 'error', 'message': '请选择文件'}), 400
    import time
    saved = 0
    for file in files:
        filename = os.path.basename(file.filename or '').strip()
        if not filename:
            continue
        base, ext = os.path.splitext(filename)
        target = os.path.join(CRAWLED_DIR, filename)
        if os.path.exists(target):
            filename = f"{base}_{int(time.time() * 1000)}{ext}"
            target = os.path.join(CRAWLED_DIR, filename)
        file.save(target)
        saved += 1
    _invalidate_files_cache()
    _invalidate_knowledge_cache()
    return jsonify({'status': 'success', 'message': f'已上传 {saved} 个文件'})


@system.route('/api/files/create_folder', methods=['POST'])
def create_folder():
    os.makedirs(CRAWLED_DIR, exist_ok=True)
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'status': 'error', 'message': '请输入文件夹名称'}), 400
    if name in {'.', '..'} or ('/' in name) or ('\\' in name) or (os.path.basename(name) != name):
        return jsonify({'status': 'error', 'message': '文件夹名称不合法'}), 400
    target = os.path.join(CRAWLED_DIR, name)
    if os.path.exists(target):
        return jsonify({'status': 'error', 'message': '文件夹已存在'}), 400
    try:
        os.makedirs(target, exist_ok=False)
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500
    _invalidate_files_cache()
    _invalidate_knowledge_cache()
    return jsonify({'status': 'success', 'message': '新建文件夹成功'})


@system.route('/api/files/delete', methods=['POST'])
def delete_files():
    os.makedirs(CRAWLED_DIR, exist_ok=True)
    data = request.get_json(silent=True) or {}
    paths = data.get('paths') or []
    single = data.get('path')
    if single:
        paths.append(single)
    if not paths:
        return jsonify({'status': 'error', 'message': '请选择要删除的文件'}), 400
    deleted = 0
    errors = []
    for rel in paths:
        if str(rel).strip() == '未分类':
            uncategorized_deleted = 0
            for name in os.listdir(CRAWLED_DIR):
                full_path = os.path.join(CRAWLED_DIR, name)
                if not os.path.isfile(full_path):
                    continue
                try:
                    os.remove(full_path)
                    uncategorized_deleted += 1
                except Exception:
                    pass
            if uncategorized_deleted > 0:
                deleted += 1
            else:
                errors.append(rel)
            continue
        norm, full = resolve_crawled_path(rel)
        if not full or not os.path.exists(full):
            errors.append(rel)
            continue
        try:
            if os.path.isdir(full):
                shutil.rmtree(full)
            else:
                os.remove(full)
            deleted += 1
        except Exception:
            errors.append(rel)
    if deleted == len(paths):
        _invalidate_files_cache()
        _invalidate_knowledge_cache()
        return jsonify({'status': 'success', 'deleted': deleted, 'errors': []})
    if deleted > 0:
        _invalidate_files_cache()
        _invalidate_knowledge_cache()
        return jsonify({
            'status': 'success',
            'message': f'部分删除成功：已删除 {deleted} 项，失败 {len(errors)} 项',
            'deleted': deleted,
            'errors': errors
        })
    return jsonify({
        'status': 'error',
        'message': '删除失败，请检查文件是否被占用或路径是否存在',
        'deleted': 0,
        'errors': errors
    }), 500


@system.route('/api/files/rename', methods=['POST'])
def rename_file():
    data = request.get_json(silent=True) or {}
    old_name = (data.get('old_name') or '').strip()
    new_name = (data.get('new_name') or '').strip()
    
    if not old_name:
        return jsonify({'status': 'error', 'message': '请指定要重命名的文件夹'}), 400
    if not new_name:
        return jsonify({'status': 'error', 'message': '请输入新名称'}), 400
    if old_name == new_name:
        return jsonify({'status': 'success', 'message': '名称未改变'}), 200
    
    if new_name in {'.', '..'} or ('/' in new_name) or ('\\' in new_name):
        return jsonify({'status': 'error', 'message': '文件夹名称不合法'}), 400
    
    new_path = os.path.join(CRAWLED_DIR, new_name)
    if os.path.exists(new_path):
        return jsonify({'status': 'error', 'message': '目标名称已存在'}), 400
    
    if old_name == '未分类':
        try:
            os.makedirs(new_path, exist_ok=False)
            moved = 0
            for name in os.listdir(CRAWLED_DIR):
                full_path = os.path.join(CRAWLED_DIR, name)
                if not os.path.isfile(full_path):
                    continue
                dest_path = os.path.join(new_path, name)
                os.rename(full_path, dest_path)
                moved += 1
        except Exception as e:
            try:
                if os.path.exists(new_path):
                    shutil.rmtree(new_path)
            except Exception:
                pass
            return jsonify({'status': 'error', 'message': str(e)}), 500
    else:
        if '/' in old_name:
            parts = old_name.split('/')
            if len(parts) == 2:
                parent_dir, sub_dir = parts
                old_path = os.path.join(CRAWLED_DIR, parent_dir, sub_dir)
                new_path = os.path.join(CRAWLED_DIR, parent_dir, new_name)
            else:
                return jsonify({'status': 'error', 'message': '路径格式错误'}), 400
        else:
            old_path = os.path.join(CRAWLED_DIR, old_name)
        
        if not os.path.exists(old_path):
            return jsonify({'status': 'error', 'message': '文件夹不存在'}), 400
        if os.path.exists(new_path):
            return jsonify({'status': 'error', 'message': '目标名称已存在'}), 400
        
        try:
            os.rename(old_path, new_path)
        except Exception as e:
            return jsonify({'status': 'error', 'message': str(e)}), 500
    
    _invalidate_files_cache()
    _invalidate_knowledge_cache()
    return jsonify({'status': 'success', 'message': '重命名成功'})


@system.route('/api/files/download', methods=['GET'])
def download_file():
    rel_path = request.args.get('path')
    norm, full = resolve_crawled_path(rel_path)
    if not full or not os.path.exists(full) or os.path.isdir(full):
        return abort(404)
    return send_from_directory(CRAWLED_DIR, norm, as_attachment=True)


@system.route('/api/files/preview', methods=['GET'])
def preview_file():
    rel_path = request.args.get('path')
    norm, full = resolve_crawled_path(rel_path)
    if not full or not os.path.exists(full) or os.path.isdir(full):
        return abort(404)
    ext = os.path.splitext(full)[1].lower()
    if ext != '.pdf':
        return jsonify({'status': 'error', 'message': '仅支持PDF预览'}), 400
    response = send_file(full, as_attachment=False, mimetype='application/pdf')
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response
