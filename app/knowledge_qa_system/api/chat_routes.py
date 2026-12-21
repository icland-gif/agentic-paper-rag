from functools import wraps
import datetime
import json
import os
import threading
import time
import uuid

import json as _json

from flask import (
    Blueprint, current_app, jsonify, render_template, request,
    Response, stream_with_context,
)

from ..pg_pool import get_pg_conn, ensure_pg_tables
from ..cache import cache
from ..utils.local_rag_client import (
    chat_completion_local,
    chat_completion_local_stream,
    create_local_chat,
    create_local_session,
    delete_local_chat,
    get_chat_runtime_config,
    get_local_chat,
    get_local_chats,
    update_local_chat,
)

chat_bp = Blueprint("chat_bp", __name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEGACY_CHAT_HISTORY_DIR = os.path.join(BASE_DIR, "data", "chat_histories")
LEGACY_CHAT_METADATA_DIR = os.path.join(BASE_DIR, "data", "chat_metadata")
_DB_INIT_LOCK = threading.Lock()
_DB_READY = False

# ── Redis cache configuration ──────────────────────────────────────────────
_REDIS_CACHE_TTL = int(os.getenv("REDIS_CACHE_TTL", "300"))
_CHAT_HISTORY_PREFIX = "chat:history"
_CHAT_SESSION_PREFIX = "chat:session"


class ApiError(Exception):
    def __init__(self, message: str, status_code: int = 400, code: str = "BAD_REQUEST"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class StorageError(ApiError):
    def __init__(self, message: str):
        super().__init__(message=message, status_code=500, code="STORAGE_ERROR")


def _api_ok(data=None):
    return jsonify({"status": "success", "data": data})


def _api_guard(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except ApiError as err:
            return jsonify({"status": "error", "code": err.code, "message": err.message}), err.status_code
        except Exception as err:
            current_app.logger.exception("Unhandled chat route error: %s", err)
            return jsonify({"status": "error", "code": "INTERNAL_ERROR", "message": "Internal server error"}), 500

    return wrapper


def _ensure_db():
    global _DB_READY
    if _DB_READY:
        return
    with _DB_INIT_LOCK:
        if _DB_READY:
            return
        ensure_pg_tables()
        _DB_READY = True


def _get_conn():
    _ensure_db()
    return get_pg_conn()


def _to_int_timestamp(value):
    try:
        return int(value)
    except Exception:
        return int(time.time() * 1000)


def _normalize_refs(value):
    if isinstance(value, list):
        return value
    return []


def _row_to_message(row):
    refs = []
    raw_refs = row["references_json"]
    if raw_refs:
        try:
            refs = json.loads(raw_refs)
        except Exception:
            refs = []
    msg = {
        "role": row["role"],
        "content": row["content"],
        "timestamp": int(row["ts_ms"]),
    }
    if refs:
        msg["references"] = refs
    return msg


def _legacy_history_file(chat_id):
    return os.path.join(LEGACY_CHAT_HISTORY_DIR, f"{chat_id}.json")


def _legacy_metadata_file(chat_id):
    return os.path.join(LEGACY_CHAT_METADATA_DIR, f"{chat_id}.json")


def _migrate_history_if_needed(chat_id):
    file_path = _legacy_history_file(chat_id)
    if not os.path.exists(file_path):
        return
    conn = _get_conn()
    try:
        row = conn.execute("SELECT COUNT(1) AS c FROM chat_messages WHERE chat_id = %s", (chat_id,)).fetchone()
        if int(row["c"]) > 0:
            return
        with open(file_path, "r", encoding="utf-8") as f:
            history = json.load(f)
        if not isinstance(history, list):
            return
        for item in history:
            if not isinstance(item, dict):
                continue
            conn.execute(
                "INSERT INTO chat_messages(chat_id, role, content, ts_ms, references_json) VALUES(%s, %s, %s, %s, %s)",
                (
                    str(chat_id),
                    str(item.get("role") or "assistant"),
                    str(item.get("content") or ""),
                    _to_int_timestamp(item.get("timestamp")),
                    json.dumps(_normalize_refs(item.get("references")), ensure_ascii=False),
                ),
            )
        conn.commit()
    except Exception as err:
        raise StorageError(f"迁移聊天历史失败: {err}")
    finally:
        conn.close()


def _migrate_session_if_needed(chat_id):
    file_path = _legacy_metadata_file(chat_id)
    if not os.path.exists(file_path):
        return
    conn = _get_conn()
    try:
        row = conn.execute("SELECT session_id FROM chat_sessions WHERE chat_id = %s", (chat_id,)).fetchone()
        if row and row["session_id"]:
            return
        with open(file_path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        session_id = (payload or {}).get("session_id")
        if not session_id:
            return
        conn.execute(
            "INSERT INTO chat_sessions(chat_id, session_id, updated_at_ms) VALUES(%s, %s, %s) "
            "ON CONFLICT(chat_id) DO UPDATE SET session_id=excluded.session_id, updated_at_ms=excluded.updated_at_ms",
            (chat_id, str(session_id), int(time.time() * 1000)),
        )
        conn.commit()
    except Exception as err:
        raise StorageError(f"迁移会话元数据失败: {err}")
    finally:
        conn.close()


def _append_chat_message(chat_id, message):
    refs = _normalize_refs(message.get("references"))
    conn = _get_conn()
    try:
        conn.execute(
            "INSERT INTO chat_messages(chat_id, role, content, ts_ms, references_json) VALUES(%s, %s, %s, %s, %s)",
            (
                str(chat_id),
                str(message.get("role") or "assistant"),
                str(message.get("content") or ""),
                _to_int_timestamp(message.get("timestamp")),
                json.dumps(refs, ensure_ascii=False),
            ),
        )
        conn.commit()
        _invalidate_chat_cache(chat_id)
    except Exception as err:
        raise StorageError(f"写入聊天记录失败: {err}")
    finally:
        conn.close()


def _read_chat_history(chat_id):
    _migrate_history_if_needed(chat_id)
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT role, content, ts_ms, references_json FROM chat_messages WHERE chat_id = %s ORDER BY id ASC",
            (chat_id,),
        ).fetchall()
        return [_row_to_message(row) for row in rows]
    except Exception as err:
        raise StorageError(f"读取聊天记录失败: {err}")
    finally:
        conn.close()


def _replace_chat_history(chat_id, history):
    conn = _get_conn()
    try:
        conn.execute("DELETE FROM chat_messages WHERE chat_id = %s", (chat_id,))
        for item in history or []:
            if not isinstance(item, dict):
                continue
            conn.execute(
                "INSERT INTO chat_messages(chat_id, role, content, ts_ms, references_json) VALUES(%s, %s, %s, %s, %s)",
                (
                    str(chat_id),
                    str(item.get("role") or "assistant"),
                    str(item.get("content") or ""),
                    _to_int_timestamp(item.get("timestamp")),
                    json.dumps(_normalize_refs(item.get("references")), ensure_ascii=False),
                ),
            )
        conn.commit()
        _invalidate_chat_cache(chat_id)
    except Exception as err:
        raise StorageError(f"覆盖聊天记录失败: {err}")
    finally:
        conn.close()


def _delete_history_by_index(chat_id, index):
    conn = _get_conn()
    try:
        rows = conn.execute("SELECT id FROM chat_messages WHERE chat_id = %s ORDER BY id ASC", (chat_id,)).fetchall()
        if index < 0 or index >= len(rows):
            raise ApiError("索引超出范围", 400, "INVALID_INDEX")
        target_id = int(rows[index]["id"])
        conn.execute("DELETE FROM chat_messages WHERE id = %s", (target_id,))
        conn.commit()
        _invalidate_chat_cache(chat_id)
    finally:
        conn.close()


def _rollback_history_to_index(chat_id, index):
    """回滚对话历史到指定索引：保留 index 及之前的消息，删除 index 之后的所有消息"""
    conn = _get_conn()
    try:
        rows = conn.execute("SELECT id FROM chat_messages WHERE chat_id = %s ORDER BY id ASC", (chat_id,)).fetchall()
        if index < 0 or index >= len(rows):
            raise ApiError("索引超出范围", 400, "INVALID_INDEX")
        target_id = int(rows[index]["id"])
        conn.execute("DELETE FROM chat_messages WHERE chat_id = %s AND id > %s", (chat_id, target_id))
        conn.commit()
        _invalidate_chat_cache(chat_id)
    finally:
        conn.close()


def _clear_chat_history(chat_id):
    conn = _get_conn()
    try:
        conn.execute("DELETE FROM chat_messages WHERE chat_id = %s", (chat_id,))
        conn.commit()
        _invalidate_chat_cache(chat_id)
    except Exception as err:
        raise StorageError(f"清理聊天记录失败: {err}")
    finally:
        conn.close()


def _get_stored_session_id(chat_id):
    _migrate_session_if_needed(chat_id)
    conn = _get_conn()
    try:
        row = conn.execute("SELECT session_id FROM chat_sessions WHERE chat_id = %s", (chat_id,)).fetchone()
        if not row:
            return None
        return row["session_id"]
    except Exception as err:
        raise StorageError(f"读取会话元数据失败: {err}")
    finally:
        conn.close()


def _save_stored_session_id(chat_id, session_id):
    conn = _get_conn()
    try:
        conn.execute(
            "INSERT INTO chat_sessions(chat_id, session_id, updated_at_ms) VALUES(%s, %s, %s) "
            "ON CONFLICT(chat_id) DO UPDATE SET session_id=excluded.session_id, updated_at_ms=excluded.updated_at_ms",
            (str(chat_id), str(session_id), int(time.time() * 1000)),
        )
        conn.commit()
        cache.delete(f"{_CHAT_SESSION_PREFIX}:{chat_id}")
    except Exception as err:
        raise StorageError(f"保存会话元数据失败: {err}")
    finally:
        conn.close()


def _clear_session(chat_id):
    conn = _get_conn()
    try:
        conn.execute("DELETE FROM chat_sessions WHERE chat_id = %s", (chat_id,))
        conn.commit()
        cache.delete(f"{_CHAT_SESSION_PREFIX}:{chat_id}")
    except Exception as err:
        raise StorageError(f"清理会话元数据失败: {err}")
    finally:
        conn.close()


# ── Redis cache-aside helpers ──────────────────────────────────────────────

def _cached_read_chat_history(chat_id):
    """Cache-aside read: check Redis first, fall back to PostgreSQL."""
    key = f"{_CHAT_HISTORY_PREFIX}:{chat_id}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    history = _read_chat_history(chat_id)
    cache.set(key, history, ttl=_REDIS_CACHE_TTL)
    return history


def _invalidate_chat_cache(chat_id):
    """Invalidate all Redis cache keys for a given chat."""
    cache.delete(f"{_CHAT_HISTORY_PREFIX}:{chat_id}")
    cache.delete(f"{_CHAT_SESSION_PREFIX}:{chat_id}")


def _cached_get_stored_session_id(chat_id):
    """Cache-aside read for session_id."""
    key = f"{_CHAT_SESSION_PREFIX}:{chat_id}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    session_id = _get_stored_session_id(chat_id)
    if session_id:
        cache.set(key, session_id, ttl=_REDIS_CACHE_TTL)
    return session_id


@chat_bp.route("/chat", methods=["GET"])
@_api_guard
def chat_page():
    return render_template("chat.html", chat_runtime_config=get_chat_runtime_config())


@chat_bp.route("/api/chat/<chat_id>/history", methods=["GET"])
@_api_guard
def get_chat_history_api(chat_id):
    history = _cached_read_chat_history(chat_id)
    return _api_ok(history)


@chat_bp.route("/api/chat/<chat_id>/history/delete", methods=["POST"])
@_api_guard
def delete_chat_history_item_api(chat_id):
    data = request.get_json(silent=True) or {}
    index = data.get("index")
    try:
        index = int(index)
    except Exception:
        raise ApiError("参数错误", 400, "INVALID_PARAM")
    _delete_history_by_index(chat_id, index)
    return _api_ok({})


@chat_bp.route("/api/chat/<chat_id>/history/rollback", methods=["POST"])
@_api_guard
def rollback_chat_history_api(chat_id):
    """回滚对话到指定消息：保留该消息及之前的内容，删除之后的所有消息"""
    data = request.get_json(silent=True) or {}
    index = data.get("index")
    try:
        index = int(index)
    except Exception:
        raise ApiError("参数错误", 400, "INVALID_PARAM")
    _rollback_history_to_index(chat_id, index)
    return _api_ok({})


@chat_bp.route("/api/chat/<chat_id>/message/regenerate", methods=["POST"])
@_api_guard
def regenerate_message_api(chat_id):
    data = request.get_json(silent=True) or {}
    assistant_index = data.get("assistant_index")
    user_message = data.get("user_message")
    session_id = data.get("session_id")
    # 获取对话历史消息，用于多轮记忆
    history_messages = data.get("messages") or []
    if user_message is None or assistant_index is None:
        raise ApiError("参数错误", 400, "INVALID_PARAM")
    try:
        assistant_index = int(assistant_index)
    except Exception:
        raise ApiError("参数错误", 400, "INVALID_PARAM")
    history = _cached_read_chat_history(chat_id)
    if assistant_index < 0 or assistant_index >= len(history):
        raise ApiError("索引超出范围", 400, "INVALID_INDEX")
    target = history[assistant_index]
    if not isinstance(target, dict) or target.get("role") != "assistant":
        raise ApiError("目标不是助手消息", 400, "INVALID_TARGET")
    history.pop(assistant_index)
    _replace_chat_history(chat_id, history)
    request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
    # 使用包含历史的多轮消息
    messages = history_messages if history_messages else [{"role": "user", "content": user_message}]
    response = chat_completion_local(
        chat_id,
        messages,
        session_id=session_id,
        request_id=request_id,
    )
    if response.status_code != 200:
        raise ApiError(f"Upstream error: {response.text}", 500, "UPSTREAM_ERROR")
    resp_data = response.json()
    if not isinstance(resp_data, dict):
        raise ApiError("Upstream returned empty response", 502, "UPSTREAM_INVALID")
    data_section = resp_data.get("data") if isinstance(resp_data.get("data"), dict) else {}
    data_section["request_id"] = data_section.get("request_id") or request_id
    answer_content = data_section.get("answer", "")
    references = data_section.get("reference") if isinstance(data_section.get("reference"), list) else []
    if not references and isinstance(data_section.get("references"), list):
        references = data_section.get("references")
    data_section["reference"] = references
    data_section["references"] = references
    if answer_content:
        _append_chat_message(
            chat_id,
            {
                "role": "assistant",
                "content": answer_content,
                "timestamp": int(time.time() * 1000),
                "references": references,
            },
        )
    return _api_ok(data_section)


@chat_bp.route("/api/chat/<chat_id>/completions", methods=["POST"])
@_api_guard
def chat_completion_api(chat_id):
    data = request.get_json(silent=True) or {}
    messages = data.get("messages") or []
    session_id = data.get("session_id")
    if not messages:
        raise ApiError("No messages provided", 400, "INVALID_PARAM")
    user_msg = dict(messages[-1] or {})
    if "timestamp" not in user_msg:
        user_msg["timestamp"] = int(time.time() * 1000)
    request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
    _append_chat_message(chat_id, user_msg)
    response = chat_completion_local(chat_id, messages, session_id=session_id, request_id=request_id)
    if response.status_code != 200:
        raise ApiError(f"Upstream error: {response.text}", 500, "UPSTREAM_ERROR")
    resp_data = response.json()
    if not isinstance(resp_data, dict):
        raise ApiError("Upstream returned empty response", 502, "UPSTREAM_INVALID")
    data_section = resp_data.get("data") if isinstance(resp_data.get("data"), dict) else {}
    data_section["request_id"] = data_section.get("request_id") or request_id
    current_app.logger.info(
        "chat_api_request %s",
        json.dumps(
            {
                "request_id": request_id,
                "chat_id": chat_id,
                "message_count": len(messages),
                "session_id": session_id,
            },
            ensure_ascii=False,
        ),
    )
    answer_content = data_section.get("answer", "")
    references = data_section.get("reference") if isinstance(data_section.get("reference"), list) else []
    if not references and isinstance(data_section.get("references"), list):
        references = data_section.get("references")
    data_section["reference"] = references
    data_section["references"] = references
    if answer_content:
        _append_chat_message(
            chat_id,
            {
                "role": "assistant",
                "content": answer_content,
                "timestamp": int(time.time() * 1000),
                "references": references,
            },
        )
    return _api_ok(data_section)


@chat_bp.route("/api/chat/<chat_id>/completions/stream", methods=["POST"])
def chat_completion_stream_api(chat_id):
    """SSE streaming endpoint.  Returns ``text/event-stream`` of tokens."""
    data = request.get_json(silent=True) or {}
    messages = data.get("messages") or []
    session_id = data.get("session_id")

    if not messages:
        return jsonify({"status": "error", "code": "INVALID_PARAM", "message": "No messages provided"}), 400

    user_msg = dict(messages[-1] or {})
    if "timestamp" not in user_msg:
        user_msg["timestamp"] = int(time.time() * 1000)
    request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex

    # Save user message to history
    _append_chat_message(chat_id, user_msg)

    def generate():
        full_answer = ""
        references_seen = []
        try:
            for event in chat_completion_local_stream(
                chat_id, messages, session_id=session_id, request_id=request_id
            ):
                if "error" in event:
                    yield f"data: {_json.dumps({'type': 'error', 'message': event['error']}, ensure_ascii=False)}\n\n"
                    return
                if event.get("done"):
                    full_answer = event.get("answer", full_answer)
                    references_seen = event.get("references", [])
                    yield f"data: {_json.dumps({'type': 'done', 'answer': full_answer, 'references': references_seen, 'request_id': request_id}, ensure_ascii=False)}\n\n"
                else:
                    yield f"data: {_json.dumps({'type': 'token', 'content': event['token']}, ensure_ascii=False)}\n\n"
        except Exception as e:
            current_app.logger.exception("SSE stream error: %s", e)
            yield f"data: {_json.dumps({'type': 'error', 'message': str(e)}, ensure_ascii=False)}\n\n"
        finally:
            # Save assistant message to history after streaming completes
            if full_answer:
                try:
                    _append_chat_message(
                        chat_id,
                        {
                            "role": "assistant",
                            "content": full_answer,
                            "timestamp": int(time.time() * 1000),
                            "references": references_seen,
                        },
                    )
                except Exception:
                    pass

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@chat_bp.route("/api/chat/<chat_id>/session", methods=["POST"])
@_api_guard
def create_session_api(chat_id):
    stored_session_id = _cached_get_stored_session_id(chat_id)
    if stored_session_id:
        return _api_ok({"id": stored_session_id, "name": "Existing Session"})
    name = f"System Session {datetime.datetime.now().strftime('%Y-%m-%d')}"
    result = create_local_session(chat_id, name)
    if result.get("code") != 0:
        raise ApiError(result.get("message") or "create session failed", 500, "UPSTREAM_ERROR")
    session_data = result.get("data") or {}
    new_session_id = session_data.get("id")
    if new_session_id:
        _save_stored_session_id(chat_id, new_session_id)
    return _api_ok(session_data)


@chat_bp.route("/api/chat/create", methods=["POST"])
@_api_guard
def create_chat_api():
    payload = request.get_json(silent=True) or {}
    name = payload.get("name")
    if not name:
        raise ApiError("请输入对话标题", 400, "INVALID_PARAM")
    result = create_local_chat(name)
    if result.get("code") != 0:
        raise ApiError(result.get("message") or "create chat failed", 500, "UPSTREAM_ERROR")
    return _api_ok(result.get("data"))


@chat_bp.route("/api/chat/list", methods=["GET"])
@_api_guard
def list_chats_api():
    result = get_local_chats()
    if result.get("code") != 0:
        raise ApiError(result.get("message") or "list chat failed", 500, "UPSTREAM_ERROR")
    chats = result.get("data", [])
    for chat in chats:
        if chat.get("create_time"):
            dt = datetime.datetime.fromtimestamp(chat.get("create_time") / 1000.0)
            chat["create_time_str"] = dt.strftime("%Y-%m-%d %H:%M:%S")
        prompt_config = chat.get("prompt")
        if isinstance(prompt_config, dict):
            chat["prompt_text"] = prompt_config.get("prompt", "")
            chat["similarity_threshold"] = prompt_config.get("similarity_threshold", 0.2)
            chat["top_n"] = prompt_config.get("top_n", 8)
            chat["prompt"] = prompt_config.get("prompt", "")
        elif not chat.get("prompt"):
            chat["prompt"] = chat.get("description", "")
            chat["similarity_threshold"] = 0.2
            chat["top_n"] = 8
        if "datasets" in chat and isinstance(chat["datasets"], list):
            chat["dataset_ids"] = [d.get("id") for d in chat["datasets"] if isinstance(d, dict) and d.get("id")]
    return _api_ok(chats)


@chat_bp.route("/api/chat/<chat_id>/update", methods=["POST"])
@_api_guard
def update_chat_api(chat_id):
    data = request.get_json(silent=True) or {}
    current_res = get_local_chat(chat_id)
    if current_res.get("code") != 0:
        raise ApiError(f"Fetch failed: {current_res.get('message')}", 500, "UPSTREAM_ERROR")
    current_chat = current_res.get("data", {})
    update_data = {}
    current_prompt_config = current_chat.get("prompt", {})
    if not isinstance(current_prompt_config, dict):
        current_prompt_config = {
            "prompt": current_chat.get("description", "") or "You are a helpful assistant.",
            "variables": [{"key": "knowledge", "optional": False}],
        }
    current_prompt_config["empty_response"] = None
    if "kb_ids" in data:
        update_data["dataset_ids"] = data["kb_ids"]
    if "name" in data:
        update_data["name"] = data["name"]
    if "prompt" in data:
        user_prompt = data["prompt"]
        update_data["description"] = user_prompt
        current_prompt_config["prompt"] = user_prompt
    if "similarity_threshold" in data:
        try:
            current_prompt_config["similarity_threshold"] = float(data["similarity_threshold"])
        except Exception:
            pass
    if "top_n" in data:
        try:
            current_prompt_config["top_n"] = int(data["top_n"])
        except Exception:
            pass
    variables = current_prompt_config.get("variables", [])
    knowledge_var = next((v for v in variables if v.get("key") == "knowledge"), None)
    if not knowledge_var:
        knowledge_var = {"key": "knowledge", "optional": False}
        variables.append(knowledge_var)
        current_prompt_config["variables"] = variables
    if not knowledge_var.get("optional", False):
        current_prompt_text = current_prompt_config.get("prompt", "")
        if "{knowledge}" not in current_prompt_text:
            current_prompt_config["prompt"] = (current_prompt_text + "\n\nReference:\n{knowledge}").strip()
    update_data["prompt"] = current_prompt_config
    result = update_local_chat(chat_id, update_data)
    if result.get("code") != 0:
        raise ApiError(result.get("message") or "update chat failed", 500, "UPSTREAM_ERROR")
    return _api_ok({})


@chat_bp.route("/api/chat/<chat_id>/delete", methods=["POST"])
@_api_guard
def delete_chat_api(chat_id):
    result = delete_local_chat(chat_id)
    if result.get("code") != 0:
        raise ApiError(result.get("message") or "delete chat failed", 500, "UPSTREAM_ERROR")
    _clear_chat_history(chat_id)
    _clear_session(chat_id)
    return _api_ok({})


@chat_bp.route("/api/chat/<chat_id>/copy", methods=["POST"])
@_api_guard
def copy_chat_api(chat_id):
    current_res = get_local_chat(chat_id)
    if current_res.get("code") != 0:
        raise ApiError(current_res.get("message") or "fetch chat failed", 500, "UPSTREAM_ERROR")
    current_chat = current_res.get("data", {}) or {}
    base_name = current_chat.get("name") or "对话"
    new_name = f"{base_name} - 副本"
    create_res = create_local_chat(new_name)
    if create_res.get("code") != 0:
        raise ApiError(create_res.get("message") or "create chat failed", 500, "UPSTREAM_ERROR")
    new_chat = create_res.get("data", {}) or {}
    new_chat_id = new_chat.get("id")
    if not new_chat_id:
        raise ApiError("创建对话失败", 500, "UPSTREAM_ERROR")
    update_data = {}
    prompt_config = current_chat.get("prompt", {})
    if not isinstance(prompt_config, dict):
        prompt_config = {
            "prompt": current_chat.get("description", "") or "You are a helpful assistant.",
            "variables": [{"key": "knowledge", "optional": False}],
        }
    prompt_config["empty_response"] = None
    variables = prompt_config.get("variables", [])
    knowledge_var = next((v for v in variables if v.get("key") == "knowledge"), None)
    if not knowledge_var:
        variables.append({"key": "knowledge", "optional": False})
        prompt_config["variables"] = variables
        knowledge_var = {"key": "knowledge", "optional": False}
    if not knowledge_var.get("optional", False):
        current_prompt_text = prompt_config.get("prompt", "")
        if "{knowledge}" not in current_prompt_text:
            prompt_config["prompt"] = (current_prompt_text + "\n\nReference:\n{knowledge}").strip()
    update_data["prompt"] = prompt_config
    dataset_ids = current_chat.get("dataset_ids")
    if not dataset_ids and isinstance(current_chat.get("datasets"), list):
        dataset_ids = [d.get("id") for d in current_chat.get("datasets") if isinstance(d, dict) and d.get("id")]
    if dataset_ids:
        update_data["dataset_ids"] = dataset_ids
    if current_chat.get("description"):
        update_data["description"] = current_chat.get("description")
    if update_data:
        update_res = update_local_chat(new_chat_id, update_data)
        if update_res.get("code") != 0:
            raise ApiError(update_res.get("message") or "update copied chat failed", 500, "UPSTREAM_ERROR")
    source_history = _cached_read_chat_history(chat_id)
    if source_history:
        _replace_chat_history(new_chat_id, source_history)
    return _api_ok({"id": new_chat_id, "name": new_name})


@chat_bp.route("/api/chat/<chat_id>/regenerate", methods=["POST"])
@_api_guard
def regenerate_chat_session_api(chat_id):
    _clear_chat_history(chat_id)
    _clear_session(chat_id)
    name = f"System Session {datetime.datetime.now().strftime('%Y-%m-%d')}"
    result = create_local_session(chat_id, name)
    if result.get("code") != 0:
        raise ApiError(result.get("message") or "regenerate session failed", 500, "UPSTREAM_ERROR")
    session_data = result.get("data") or {}
    new_session_id = session_data.get("id")
    if new_session_id:
        _save_stored_session_id(chat_id, new_session_id)
    return _api_ok({"session_id": new_session_id})
