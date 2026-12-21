import asyncio
import datetime
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import threading
import time
import uuid
from typing import Dict, List, Optional, Tuple, Set

# Query rewriting — imported lazily to avoid circular imports
_query_rewriter = None


def _get_query_rewriter():
    global _query_rewriter
    if _query_rewriter is None:
        from .query_rewriter import rewrite_query as _rw

        _query_rewriter = _rw
    return _query_rewriter


# Query routing (Agentic RAG Phase 1) — lazy import
_query_router = None


def _get_query_router():
    global _query_router
    if _query_router is None:
        from .query_router import QueryRouter

        _query_router = QueryRouter()
    return _query_router

import tiktoken
from dotenv import load_dotenv
from openai import OpenAI

# Load .env from project root (RAGCrawler/.env) first, then CWD .env as overrides.
# We must NOT rely on CWD because the Flask app runs from knowledge_qa_system/
# which has a partial .env file missing timeout and Phase 1-4 settings.
_project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
load_dotenv(os.path.join(_project_root, ".env"))
load_dotenv()  # CWD .env as overrides (does not replace already-set vars by default)

# ── Token 估算（用于上下文窗口管理）──

_tokenizer = None


def _get_tokenizer():
    """懒加载 tiktoken 编码器（cl100k_base 兼容 OpenAI/SiliconFlow API）。"""
    global _tokenizer
    if _tokenizer is None:
        try:
            _tokenizer = tiktoken.get_encoding("cl100k_base")
        except Exception:
            _tokenizer = False  # 标记失败，后续走 fallback
    return _tokenizer if _tokenizer is not False else None


def _estimate_tokens(text: str) -> int:
    """估算文本 token 数；编码器不可用时回退到字符估算。"""
    if not text:
        return 0
    enc = _get_tokenizer()
    if enc:
        try:
            return len(enc.encode(text))
        except Exception:
            pass
    # Fallback: 中文字符 ~1.5 tokens，英文约 4 字符/token
    chinese_chars = sum(1 for c in text if '一' <= c <= '鿿' or '㐀' <= c <= '䶿')
    other_chars = len(text) - chinese_chars
    return int(chinese_chars * 1.2 + other_chars * 0.3)


def _estimate_messages_tokens(messages: list) -> int:
    """估算消息列表的总 token 数（含角色开销）。"""
    total = 0
    for msg in messages:
        total += _estimate_tokens(str(msg.get("content", "")))
        total += 4  # 每条消息的角色/格式开销
    return total


def _truncate_history_by_tokens(history_messages: list, max_history_tokens: int) -> list:
    """按 token 预算截断历史消息，保留最新的消息在前。"""
    if max_history_tokens <= 0:
        return []
    truncated = []
    current_tokens = 0
    for msg in reversed(history_messages):
        role = str(msg.get("role") or "user")
        content = str(msg.get("content") or "")
        if role not in ("user", "assistant") or not content:
            continue
        msg_tokens = _estimate_tokens(content) + 4
        if current_tokens + msg_tokens > max_history_tokens:
            break
        truncated.insert(0, msg)
        current_tokens += msg_tokens
    return truncated


def _get_max_context_tokens() -> int:
    """最大上下文 token 数（输入 + 输出），可通过 LOCAL_RAG_MAX_CONTEXT_TOKENS 配置。"""
    return _parse_int_env("LOCAL_RAG_MAX_CONTEXT_TOKENS", 32768, min_value=4096)


def _get_max_output_tokens() -> int:
    """最大输出 token 数，可通过 LOCAL_RAG_MAX_OUTPUT_TOKENS 配置。"""
    return _parse_int_env("LOCAL_RAG_MAX_OUTPUT_TOKENS", 4096, min_value=256)


# ── 对话记忆总结摘要策略 ──

def _summary_enabled() -> bool:
    """是否启用对话总结摘要策略。"""
    return _parse_bool_env("LOCAL_RAG_SUMMARY_ENABLED", True)


def _summary_max_tokens() -> int:
    """摘要目标最大 token 数。"""
    return _parse_int_env("LOCAL_RAG_SUMMARY_MAX_TOKENS", 800, min_value=128)


def _summary_trigger_ratio() -> float:
    """当历史消息 token 数超过预算的这个比例时，触发总结。"""
    return _parse_float_env("LOCAL_RAG_SUMMARY_TRIGGER_RATIO", 0.7, min_value=0.3)


def _summarize_messages(messages: list, client, model: str) -> str:
    """调用 LLM 将一批消息总结为简洁的对话摘要。

    返回空字符串表示总结失败（调用方应回退到直接截断）。
    """
    if not messages:
        return ""
    # 构建待总结的对话文本
    lines = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        content = str(msg.get("content") or "")
        if role not in ("user", "assistant") or not content:
            continue
        label = "用户" if role == "user" else "助手"
        # 截断过长内容，避免总结请求本身超 token
        truncated = content[:2000]
        lines.append(f"{label}: {truncated}")
    if not lines:
        return ""

    dialogue_text = "\n".join(lines)
    summary_prompt = (
        "你是一个对话总结助手。请用中文将以下对话内容总结为一段简洁的摘要（不超过300字），"
        "只提取关键信息：用户问了什么主题、给出了什么重要信息、助手做了哪些关键回答。"
        "不要逐条复述，只保留对后续对话有帮助的上下文要点。"
        f"\n\n对话内容：\n{dialogue_text}"
    )

    try:
        completion = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": summary_prompt}],
            max_tokens=min(_summary_max_tokens(), 1200),
            temperature=0.2,
            timeout=30.0,
        )
        result = (completion.choices[0].message.content or "").strip()
        return result
    except Exception:
        return ""


def _build_history_with_summary(
    history_messages: list,
    history_budget: int,
    client,
    model: str,
) -> Tuple[list, str]:
    """使用总结摘要策略构建历史消息列表。

    策略：
    1. 如果全部历史在预算内 → 直接返回全部历史，摘要为空
    2. 如果超出预算 → 从新到旧保留能放入预算的消息，其余总结为摘要

    Returns:
        (truncated_history, summary_text)
        - truncated_history: 保留的近期消息列表
        - summary_text: 早期消息的摘要（可能为空字符串）
    """
    if not history_messages:
        return [], ""

    if not _summary_enabled():
        # 未启用摘要 → 回退到简单截断
        return _truncate_history_by_tokens(history_messages, history_budget), ""

    # 过滤出有效的 user/assistant 消息
    valid_msgs = [
        m for m in history_messages
        if str(m.get("role") or "") in ("user", "assistant") and str(m.get("content") or "")
    ]
    if not valid_msgs:
        return [], ""

    # 估算全部历史 token 数
    total_history_tokens = _estimate_messages_tokens(valid_msgs)

    # 判断是否需要总结
    trigger_threshold = int(history_budget * _summary_trigger_ratio())
    if total_history_tokens <= trigger_threshold:
        # 全部历史在预算内，无需总结
        return valid_msgs, ""

    # 需要总结：从最新消息往前，保留能放入预算的消息
    recent_msgs = []
    recent_tokens = 0
    overflow_msgs = []

    for msg in reversed(valid_msgs):
        msg_tokens = _estimate_tokens(str(msg.get("content", ""))) + 4
        if recent_tokens + msg_tokens <= history_budget:
            recent_msgs.insert(0, msg)
            recent_tokens += msg_tokens
        else:
            overflow_msgs.insert(0, msg)

    # 如果溢出消息太少（少于 2 条），不值得总结，直接用截断
    if len(overflow_msgs) < 2:
        return recent_msgs, ""

    # 总结溢出的早期消息
    summary = _summarize_messages(overflow_msgs, client, model)

    # 如果总结失败或太短，回退到纯截断
    if not summary or len(summary) < 10:
        return recent_msgs, ""

    return recent_msgs, summary


# ── Document summary generation (two-stage retrieval) ───────────────────

def _generate_doc_summary(text: str, doc_name: str) -> str:
    """Generate a short document summary via LLM for two-stage retrieval.

    Falls back to first 500 chars of *text* if LLM is unavailable or the call
    fails. The summary is used as a coarse filter to select candidate documents
    before fine-grained chunk retrieval.
    """
    text = (text or "").strip()
    if not text:
        return ""

    chat_provider = _resolve_provider_for("chat")
    api_key, base_url = _resolve_provider_credentials(chat_provider)
    if not api_key:
        return text[:500]

    model = os.getenv("LOCAL_RAG_CHAT_MODEL") or os.getenv("DASHSCOPE_MODEL") or "THUDM/GLM-4-9B-0414"

    # Multi-segment sampling: head + middle + tail to cover long documents
    text_len = len(text)
    if text_len <= 3000:
        input_text = text
    else:
        head = text[:1500]
        mid_start = max(0, text_len // 2 - 750)
        mid = text[mid_start:mid_start + 1500]
        tail = text[-1500:]
        input_text = f"{head}\n\n[...]\n\n{mid}\n\n[...]\n\n{tail}"

    prompt = (
        "Summarize this document in 2-3 sentences (in the same language as the document), "
        "capturing its main topic and key points. The excerpts below are sampled from "
        "the beginning, middle, and end of the document.\n\n"
        f"Document name: {doc_name}\n\n"
        f"Content:\n{input_text}"
    )

    try:
        timeout_sec = 30.0
        client = _get_openai_client(chat_provider, model, api_key, base_url, timeout_sec)
        completion = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=_two_stage_summary_max_tokens(),
            temperature=_two_stage_summary_temperature(),
            timeout=timeout_sec,
        )
        result = (completion.choices[0].message.content or "").strip()
        return result or text[:500]
    except Exception:
        return text[:500]


# ── hybrid search (dense + sparse) ──────────────────────────────────────
_HYBRID_RETRIEVER_CACHE: dict = {}
_HYBRID_IMPORT_FAILED = False
_RERANKER_CACHE: dict = {}
_RERANK_IMPORT_FAILED = False
_CHUNK_MAP_CACHE: dict = {}  # dataset_id -> (chunk_count, chunk_to_doc dict)

# ── File I/O caches (TTL-based) ────────────────────────────────────────
_DOCS_READ_CACHE: dict = {}     # dataset_id -> (mtime, docs_list)
_TEXT_EXTRACT_CACHE: dict = {}  # file_path -> (mtime, extracted_text)
_IO_CACHE_MAX_SIZE = 256
_IO_CACHE_TTL_SEC = 30.0  # seconds before re-checking mtime


def _prune_io_cache(cache: dict) -> None:
    """Drop oldest entries if cache exceeds max size."""
    if len(cache) <= _IO_CACHE_MAX_SIZE:
        return
    # Keep the most recently accessed entries
    excess = len(cache) - _IO_CACHE_MAX_SIZE
    keys_to_drop = list(cache.keys())[:excess]
    for k in keys_to_drop:
        cache.pop(k, None)
try:
    from minirag.retrieval import HybridRetriever, create_retriever_from_env
    from minirag.retrieval import Reranker, create_reranker_from_env
except Exception:
    HybridRetriever = None  # type: ignore[assignment]
    create_retriever_from_env = None  # type: ignore[assignment]
    Reranker = None  # type: ignore[assignment]
    create_reranker_from_env = None  # type: ignore[assignment]
    _HYBRID_IMPORT_FAILED = True
    _RERANK_IMPORT_FAILED = True

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_RAG_ROOT = os.path.join(BASE_DIR, "data", "local_rag")
DATASETS_FILE = os.path.join(LOCAL_RAG_ROOT, "datasets.json")
CHATS_FILE = os.path.join(LOCAL_RAG_ROOT, "chats.json")
SESSIONS_FILE = os.path.join(LOCAL_RAG_ROOT, "sessions.json")
DOC_EXTS = {".pdf", ".txt", ".md", ".doc", ".docx"}
RAG_PROVIDER_ENV_MAP = {
    "openai": ("OPENAI_API_KEY", "OPENAI_API_BASE"),
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"),
    "gemini": ("GEMINI_API_KEY", "GEMINI_BASE_URL"),
    "deepseek": ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"),
    "moonshot": ("MOONSHOT_API_KEY", "MOONSHOT_BASE_URL"),
    "siliconflow": ("SILICONFLOW_API_KEY", "SILICONFLOW_BASE_URL"),
    "dashscope": ("DASHSCOPE_API_KEY", "DASHSCOPE_BASE_URL"),
}

_MINIRAG_CACHE: Dict[str, object] = {}
_MINIRAG_MODULES: Optional[Tuple[object, object, object, object, object]] = None
_OPENAI_CLIENT_CACHE: Dict[Tuple[str, str, str, str, float], OpenAI] = {}
_OPENAI_CLIENT_CACHE_LOCK = threading.Lock()
_LOCAL_VECTOR_INDEX_LOCK = threading.Lock()
_CHAT_TRACE_LOGGER = logging.getLogger(__name__)


class _LocalResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


def clear_minirag_cache(dataset_id: Optional[str] = None):
    if dataset_id:
        _MINIRAG_CACHE.pop(dataset_id, None)
        return
    _MINIRAG_CACHE.clear()


def _ensure_dirs():
    os.makedirs(LOCAL_RAG_ROOT, exist_ok=True)
    os.makedirs(os.path.join(LOCAL_RAG_ROOT, "datasets"), exist_ok=True)
    os.makedirs(os.path.join(LOCAL_RAG_ROOT, "minirag_cache"), exist_ok=True)


def _load_json(path: str, default):
    _ensure_dirs()
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path: str, data):
    _ensure_dirs()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _now_ms() -> int:
    return int(datetime.datetime.now().timestamp() * 1000)


def _new_id() -> str:
    return uuid.uuid4().hex


# ── PostgreSQL helpers (lazy import to avoid circular deps) ──────────────────

def _get_db_conn():
    """Return a wrapped PostgreSQL connection from the pool (lazy import)."""
    from ..pg_pool import get_pg_conn, ensure_pg_tables
    ensure_pg_tables()
    return get_pg_conn()


def _chat_row_to_dict(row) -> dict:
    """Convert a PG chats row (RealDictCursor) to the legacy chat dict format."""
    chat = {
        "id": row["id"],
        "name": row["name"] or "",
        "description": row["description"] or "",
        "dataset_ids": _json_loads_or(row.get("dataset_ids"), []),
        "create_time": int(row["create_time_ms"] or 0),
        "prompt": _json_loads_or(row.get("prompt_json"), _default_prompt()),
    }
    return chat


def _json_loads_or(text, default):
    """Parse JSON string, returning *default* on failure."""
    if not text:
        return default
    try:
        return json.loads(text)
    except Exception:
        return default


# ── Auto-migration: JSON → PostgreSQL ────────────────────────────────────────

def _migrate_chats_from_json():
    """One-time: copy chats.json rows into the PostgreSQL ``chats`` table."""
    if not os.path.exists(CHATS_FILE):
        return
    conn = _get_db_conn()
    try:
        row = conn.execute("SELECT COUNT(1) AS c FROM chats").fetchone()
        if int(row["c"]) > 0:
            return  # already migrated
    except Exception:
        return
    finally:
        conn.close()

    chats = _load_json(CHATS_FILE, [])
    if not chats:
        return

    conn = _get_db_conn()
    try:
        for chat in chats:
            conn.execute(
                "INSERT INTO chats(id, name, description, dataset_ids, create_time_ms, prompt_json) "
                "VALUES(%s, %s, %s, %s, %s, %s) ON CONFLICT(id) DO NOTHING",
                (
                    chat.get("id", _new_id()),
                    str(chat.get("name") or ""),
                    str(chat.get("description") or ""),
                    json.dumps(chat.get("dataset_ids") or [], ensure_ascii=False),
                    int(chat.get("create_time") or 0),
                    json.dumps(chat.get("prompt") or {}, ensure_ascii=False),
                ),
            )
        conn.commit()
    except Exception:
        return
    finally:
        conn.close()

    # Rename old file → .bak
    try:
        os.rename(CHATS_FILE, CHATS_FILE + ".bak")
    except Exception:
        pass


def _migrate_sessions_from_json():
    """One-time: copy sessions.json rows into the PG ``chat_sessions`` table."""
    if not os.path.exists(SESSIONS_FILE):
        return
    conn = _get_db_conn()
    try:
        row = conn.execute("SELECT COUNT(1) AS c FROM chat_sessions").fetchone()
        if int(row["c"]) > 0:
            return  # already migrated
    except Exception:
        return
    finally:
        conn.close()

    sessions = _load_json(SESSIONS_FILE, {})
    if not sessions:
        return

    conn = _get_db_conn()
    try:
        for chat_id, items in sessions.items():
            if not items:
                continue
            # Each chat can have multiple sessions in JSON; keep the newest
            newest = max(items, key=lambda x: int(x.get("create_time") or 0))
            conn.execute(
                "INSERT INTO chat_sessions(chat_id, session_id, updated_at_ms) "
                "VALUES(%s, %s, %s) ON CONFLICT(chat_id) DO NOTHING",
                (
                    str(chat_id),
                    str(newest.get("id") or _new_id()),
                    int(newest.get("create_time") or _now_ms()),
                ),
            )
        conn.commit()
    except Exception:
        return
    finally:
        conn.close()

    try:
        os.rename(SESSIONS_FILE, SESSIONS_FILE + ".bak")
    except Exception:
        pass


def _safe_name(name: str) -> str:
    name = (name or "").strip() or "untitled"
    name = re.sub(r'[<>:"/\\|?*]+', "_", name)
    return name[:180]


def _dataset_dir(dataset_id: str) -> str:
    return os.path.join(LOCAL_RAG_ROOT, "datasets", dataset_id)


def _docs_file(dataset_id: str) -> str:
    return os.path.join(_dataset_dir(dataset_id), "documents.json")


def _doc_store_dir(dataset_id: str) -> str:
    return os.path.join(_dataset_dir(dataset_id), "files")


def _read_docs(dataset_id: str) -> List[dict]:
    """Read document list with mtime-based cache to reduce disk I/O."""
    file_path = _docs_file(dataset_id)
    try:
        mtime = os.path.getmtime(file_path)
    except OSError:
        return []
    cached = _DOCS_READ_CACHE.get(dataset_id)
    if cached and cached[0] == mtime:
        return cached[1]
    docs = _load_json(file_path, [])
    _DOCS_READ_CACHE[dataset_id] = (mtime, docs)
    _prune_io_cache(_DOCS_READ_CACHE)
    return docs


def _write_docs(dataset_id: str, docs: List[dict]):
    os.makedirs(_dataset_dir(dataset_id), exist_ok=True)
    os.makedirs(_doc_store_dir(dataset_id), exist_ok=True)
    _save_json(_docs_file(dataset_id), docs)
    # Invalidate read cache so next call sees fresh data
    _DOCS_READ_CACHE.pop(dataset_id, None)
    _CHUNK_MAP_CACHE.pop(dataset_id, None)


def _extract_text_from_path(file_path: str) -> str:
    """Extract text from a file with mtime-based cache to avoid re-reading
    PDFs on every chat query."""
    if not file_path or not os.path.isfile(file_path):
        return ""
    try:
        mtime = os.path.getmtime(file_path)
    except OSError:
        return ""
    cached = _TEXT_EXTRACT_CACHE.get(file_path)
    if cached and cached[0] == mtime:
        return cached[1]

    ext = os.path.splitext(file_path)[1].lower()
    text = ""
    try:
        if ext in {".txt", ".md", ".doc", ".docx"}:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
        elif ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(file_path)
            pages = []
            for p in reader.pages:
                pages.append(p.extract_text() or "")
            extracted = "\n".join(pages).strip()
            extracted_tokens = len(_tokenize(extracted))
            min_pdf_tokens = _parse_int_env("LOCAL_RAG_PDF_MIN_TOKENS", 320, min_value=20)
            if extracted_tokens >= min_pdf_tokens:
                text = extracted
            else:
                ocr_text = _extract_pdf_ocr_text_from_path(file_path)
                ocr_tokens = len(_tokenize(ocr_text))
                if ocr_tokens >= max(min_pdf_tokens, extracted_tokens):
                    text = ocr_text
                elif _has_usable_text(extracted):
                    text = extracted
                elif _has_usable_text(ocr_text):
                    text = ocr_text
                else:
                    text = extracted
    except Exception:
        text = ""
    _TEXT_EXTRACT_CACHE[file_path] = (mtime, text)
    _prune_io_cache(_TEXT_EXTRACT_CACHE)
    return text


def _extract_text_from_bytes(filename: str, content: bytes) -> str:
    ext = os.path.splitext(filename)[1].lower()
    try:
        if ext in {".txt", ".md", ".doc", ".docx"}:
            return content.decode("utf-8", errors="ignore")
        if ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content))
            pages = []
            for p in reader.pages:
                pages.append(p.extract_text() or "")
            extracted = "\n".join(pages).strip()
            extracted_tokens = len(_tokenize(extracted))
            min_pdf_tokens = _parse_int_env("LOCAL_RAG_PDF_MIN_TOKENS", 320, min_value=20)
            if extracted_tokens >= min_pdf_tokens:
                return extracted
            ocr_text = _extract_pdf_ocr_text_from_bytes(content)
            ocr_tokens = len(_tokenize(ocr_text))
            if ocr_tokens >= max(min_pdf_tokens, extracted_tokens):
                return ocr_text
            if _has_usable_text(extracted):
                return extracted
            if _has_usable_text(ocr_text):
                return ocr_text
            return extracted
    except Exception:
        return ""
    return ""


def _has_usable_text(text: str, min_tokens: int = 12) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if len(cleaned) >= 120:
        return True
    return len(_tokenize(cleaned)) >= min_tokens


def _ocr_pdf_text_from_fitz_doc(pdf_doc) -> str:
    try:
        import fitz
        from PIL import Image
        import pytesseract
    except Exception:
        return ""
    _configure_tesseract_cmd(pytesseract)
    dpi = _parse_int_env("LOCAL_RAG_PDF_OCR_DPI", 220, min_value=96)
    max_pages = _parse_int_env("LOCAL_RAG_PDF_OCR_MAX_PAGES", 200, min_value=1)
    langs = (os.getenv("LOCAL_RAG_PDF_OCR_LANGS") or "chi_sim+eng").strip() or "chi_sim+eng"
    texts = []
    page_total = min(len(pdf_doc), max_pages)
    for idx in range(page_total):
        page = pdf_doc[idx]
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        image = Image.open(io.BytesIO(pix.tobytes("png")))
        content = (pytesseract.image_to_string(image, lang=langs) or "").strip()
        if content:
            texts.append(content)
    return "\n".join(texts).strip()


def _extract_pdf_ocr_text_from_path(file_path: str) -> str:
    try:
        import fitz
    except Exception:
        return ""
    try:
        with fitz.open(file_path) as pdf_doc:
            return _ocr_pdf_text_from_fitz_doc(pdf_doc)
    except Exception:
        return ""


def _extract_pdf_ocr_text_from_bytes(content: bytes) -> str:
    try:
        import fitz
    except Exception:
        return ""
    try:
        with fitz.open(stream=content, filetype="pdf") as pdf_doc:
            return _ocr_pdf_text_from_fitz_doc(pdf_doc)
    except Exception:
        return ""


def _configure_tesseract_cmd(pytesseract_module) -> None:
    if not pytesseract_module:
        return
    cmd_from_env = (os.getenv("TESSERACT_CMD") or "").strip()
    candidates = [
        cmd_from_env,
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            pytesseract_module.pytesseract.tesseract_cmd = candidate
            return


# \u2500\u2500 Tokenizer (aligned with minirag.retrieval._tokenize) \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500

_WORD_RE = re.compile(r"[a-zA-Z0-9]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u4e00-\u9fff\u3400-\u4dbf\u3000-\u303f\uff00-\uffef]+")


def _tokenize(text: str) -> List[str]:
    """Tokenize into lowercased words + CJK character bigrams.

    English text produces standard word-level tokens.
    CJK text produces character bigrams (sliding 2-char windows) so that
    sparse / BM25 retrieval can match sub-phrase overlap across languages.

    This is intentionally the same algorithm as ``minirag.retrieval._tokenize``
    so that the local vector index and the hybrid BM25 index use the same
    token vocabulary.
    """
    text_lower = (text or "").lower()
    tokens: List[str] = []

    # English / alphanumeric words
    for w in _WORD_RE.findall(text_lower):
        tokens.append(w)

    # CJK character bigrams (sliding window of 2 characters)
    for cjk_run in _CJK_RE.findall(text_lower):
        for i in range(len(cjk_run) - 1):
            tokens.append(cjk_run[i:i + 2])

    return tokens


def _run_async(coro):
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    if not loop.is_running():
        return loop.run_until_complete(coro)
    holder = {}

    def _runner():
        try:
            holder["result"] = asyncio.run(coro)
        except Exception as err:
            holder["error"] = err

    worker = threading.Thread(target=_runner, daemon=True)
    worker.start()
    worker.join()
    if holder.get("error"):
        raise holder["error"]
    return holder.get("result")


def _chunk_hash_id(content: str) -> str:
    return "chunk-" + hashlib.md5((content or "").encode("utf-8")).hexdigest()


def _doc_chunk_id_set(doc: dict) -> set:
    raw = doc.get("rag_chunk_ids")
    if not isinstance(raw, list):
        return set()
    return {str(x).strip() for x in raw if str(x).strip()}


def _local_vector_index_file(dataset_id: str) -> str:
    return os.path.join(_dataset_dir(dataset_id), "local_vector_index.json")


def _doc_summary_index_file(dataset_id: str) -> str:
    """Returns path to the document-level summary vector index JSON file."""
    return os.path.join(_dataset_dir(dataset_id), "doc_summary_index.json")


def _doc_summary_dense_file(dataset_id: str) -> str:
    """Returns path to the document-level summary dense embedding file (.json)."""
    return os.path.join(_dataset_dir(dataset_id), "doc_summary_dense.json")


# In-memory cache for doc summary dense embeddings
_DOC_SUMMARY_DENSE_CACHE: dict = {}  # dataset_id -> {doc_id: list[float]}


def _load_doc_summary_dense(dataset_id: str) -> dict:
    """Load cached or persisted dense embeddings for doc summaries."""
    if dataset_id in _DOC_SUMMARY_DENSE_CACHE:
        return _DOC_SUMMARY_DENSE_CACHE[dataset_id]
    payload = _load_json(_doc_summary_dense_file(dataset_id), {})
    if not isinstance(payload, dict):
        payload = {}
    _DOC_SUMMARY_DENSE_CACHE[dataset_id] = payload
    return payload


def _save_doc_summary_dense(dataset_id: str, vectors: dict) -> None:
    """Persist dense embeddings and update in-memory cache."""
    os.makedirs(_dataset_dir(dataset_id), exist_ok=True)
    _save_json(_doc_summary_dense_file(dataset_id), vectors)
    _DOC_SUMMARY_DENSE_CACHE[dataset_id] = vectors


def _clear_doc_summary_dense_cache(dataset_id: Optional[str] = None) -> None:
    """Clear the in-memory dense embedding cache."""
    if dataset_id:
        _DOC_SUMMARY_DENSE_CACHE.pop(dataset_id, None)
    else:
        _DOC_SUMMARY_DENSE_CACHE.clear()


def _load_local_vector_index(dataset_id: str) -> dict:
    payload = _load_json(_local_vector_index_file(dataset_id), {})
    if not isinstance(payload, dict):
        payload = {}
    chunks = payload.get("chunks")
    if not isinstance(chunks, list):
        chunks = []
    return {
        "version": int(payload.get("version") or 1),
        "dim": int(payload.get("dim") or _parse_int_env("LOCAL_RAG_LOCAL_VECTOR_DIM", 384, min_value=64)),
        "chunks": chunks,
    }


def _save_local_vector_index(dataset_id: str, payload: dict) -> None:
    os.makedirs(_dataset_dir(dataset_id), exist_ok=True)
    _save_json(_local_vector_index_file(dataset_id), payload)


def _vector_dim() -> int:
    return _parse_int_env("LOCAL_RAG_LOCAL_VECTOR_DIM", 384, min_value=64)


def _sparse_vector_from_text(text: str, dim: int) -> Dict[int, float]:
    tokens = _tokenize(text)
    if not tokens:
        return {}
    bucket: Dict[int, float] = {}
    for token in tokens:
        digest = hashlib.md5(token.encode("utf-8")).hexdigest()
        idx = int(digest[:8], 16) % dim
        sign = 1.0 if int(digest[8:10], 16) % 2 == 0 else -1.0
        bucket[idx] = bucket.get(idx, 0.0) + sign
    norm = math.sqrt(sum(v * v for v in bucket.values()))
    if norm <= 0:
        return {}
    return {k: (v / norm) for k, v in bucket.items() if v}


def _sparse_dot(left: Dict[int, float], right: Dict[int, float]) -> float:
    if len(left) > len(right):
        left, right = right, left
    return sum(value * right.get(key, 0.0) for key, value in left.items())


def _pack_sparse_vector(vector: Dict[int, float]) -> dict:
    if not vector:
        return {"indices": [], "values": []}
    pairs = sorted(vector.items(), key=lambda x: x[0])
    return {
        "indices": [int(k) for k, _ in pairs],
        "values": [float(v) for _, v in pairs],
    }


def _unpack_sparse_vector(payload: dict) -> Dict[int, float]:
    if not isinstance(payload, dict):
        return {}
    indices = payload.get("indices")
    values = payload.get("values")
    if not isinstance(indices, list) or not isinstance(values, list):
        return {}
    size = min(len(indices), len(values))
    vector: Dict[int, float] = {}
    for i in range(size):
        try:
            key = int(indices[i])
            value = float(values[i])
        except Exception:
            continue
        vector[key] = value
    return vector


def _remove_local_vectors_by_doc_ids(dataset_id: str, doc_ids: set) -> None:
    if not doc_ids:
        return
    with _LOCAL_VECTOR_INDEX_LOCK:
        index_payload = _load_local_vector_index(dataset_id)
        chunks = index_payload.get("chunks", [])
        index_payload["chunks"] = [c for c in chunks if str(c.get("doc_id") or "") not in doc_ids]
        _save_local_vector_index(dataset_id, index_payload)


def _upsert_local_vector_chunks(dataset_id: str, doc: dict, chunk_texts: List[str]) -> Tuple[int, List[str]]:
    doc_id = str(doc.get("id") or "").strip()
    if not doc_id or not chunk_texts:
        return 0, []
    doc_name = str(doc.get("name") or "")
    dim = _vector_dim()
    local_chunks = []
    chunk_ids = []
    for text in chunk_texts:
        chunk_text = (text or "").strip()
        if not chunk_text:
            continue
        chunk_id = _chunk_hash_id(chunk_text)
        vector = _sparse_vector_from_text(chunk_text, dim)
        if not vector:
            continue
        local_chunks.append(
            {
                "id": chunk_id,
                "doc_id": doc_id,
                "doc_name": doc_name,
                "text": chunk_text[:4000],
                "vector": _pack_sparse_vector(vector),
            }
        )
        chunk_ids.append(chunk_id)
    with _LOCAL_VECTOR_INDEX_LOCK:
        index_payload = _load_local_vector_index(dataset_id)
        existing = index_payload.get("chunks", [])
        kept = [item for item in existing if str(item.get("doc_id") or "") != doc_id]
        index_payload["version"] = 1
        index_payload["dim"] = dim
        index_payload["chunks"] = kept + local_chunks
        _save_local_vector_index(dataset_id, index_payload)
    return len(local_chunks), list(dict.fromkeys(chunk_ids))


def _query_local_vector_chunks(dataset_id: str, question: str, top_k: int,
                                doc_id_filter: Optional[set] = None) -> List[dict]:
    question = (question or "").strip()
    if not question:
        return []
    with _LOCAL_VECTOR_INDEX_LOCK:
        index_payload = _load_local_vector_index(dataset_id)
    dim = int(index_payload.get("dim") or _vector_dim())
    query_vector = _sparse_vector_from_text(question, dim)
    if not query_vector:
        return []
    scored = []
    for item in index_payload.get("chunks", []):
        # Skip chunks from non-candidate docs when doc-level filter is active
        if doc_id_filter is not None and str(item.get("doc_id") or "") not in doc_id_filter:
            continue
        row_vector = _unpack_sparse_vector(item.get("vector"))
        if not row_vector:
            continue
        cosine = _sparse_dot(query_vector, row_vector)
        score = max(0.0, min(1.0, (cosine + 1.0) * 0.5))
        if score <= 0:
            continue
        scored.append(
            {
                "id": str(item.get("id") or ""),
                "doc_id": str(item.get("doc_id") or ""),
                "doc_name": str(item.get("doc_name") or ""),
                "text": str(item.get("text") or ""),
                "distance": score,
            }
        )
    scored.sort(key=lambda x: float(x.get("distance") or 0.0), reverse=True)
    return scored[: max(1, top_k)]


# ── Document summary vector index ───────────────────────────────────────

def _load_doc_summary_index(dataset_id: str) -> dict:
    """Load the document summary vector index from disk."""
    payload = _load_json(_doc_summary_index_file(dataset_id), {})
    if not isinstance(payload, dict):
        payload = {}
    summaries = payload.get("summaries")
    if not isinstance(summaries, list):
        summaries = []
    return {
        "version": int(payload.get("version") or 1),
        "dim": int(payload.get("dim") or _vector_dim()),
        "summaries": summaries,
    }


def _save_doc_summary_index(dataset_id: str, payload: dict) -> None:
    """Persist the document summary vector index to disk."""
    os.makedirs(_dataset_dir(dataset_id), exist_ok=True)
    _save_json(_doc_summary_index_file(dataset_id), payload)


def _upsert_doc_summaries(dataset_id: str, docs_with_summaries: List[dict]) -> int:
    """Upsert document summaries into the summary vector index.

    Replaces entries by *doc_id* so that re-parsing a document updates its
    summary rather than creating a duplicate.  If dense embeddings are enabled
    (``TWO_STAGE_DOC_DENSE_ENABLED``), also generates and persists dense vectors.

    Returns:
        Number of summaries upserted.
    """
    if not docs_with_summaries:
        return 0
    dim = _vector_dim()
    entries = []
    for item in docs_with_summaries:
        doc_id = str(item.get("doc_id") or "").strip()
        summary = (item.get("summary") or "").strip()
        if not doc_id or not summary:
            continue
        vector = _sparse_vector_from_text(summary, dim)
        if not vector:
            continue
        entries.append({
            "doc_id": doc_id,
            "doc_name": str(item.get("doc_name") or ""),
            "summary": summary[:2000],
            "vector": _pack_sparse_vector(vector),
        })
    if not entries:
        return 0

    new_doc_ids = {e["doc_id"] for e in entries}
    with _LOCAL_VECTOR_INDEX_LOCK:
        index_payload = _load_doc_summary_index(dataset_id)
        existing = index_payload.get("summaries", [])
        kept = [item for item in existing if str(item.get("doc_id") or "") not in new_doc_ids]
        index_payload["version"] = 1
        index_payload["dim"] = dim
        index_payload["summaries"] = kept + entries
        _save_doc_summary_index(dataset_id, index_payload)

    # ── Dense embeddings (optional) ──
    if _two_stage_doc_dense_enabled():
        try:
            embed_provider = _resolve_provider_for("embedding")
            api_key, base_url = _resolve_provider_credentials(embed_provider)
            if api_key:
                emb_model = os.getenv("LOCAL_RAG_EMBEDDING_MODEL") or "BAAI/bge-m3"
                summaries_to_embed = [e["summary"] for e in entries]
                # Batch embed all new summaries
                embedding_client = _get_openai_client(embed_provider, emb_model, api_key, base_url, 30.0)
                emb_response = embedding_client.embeddings.create(
                    model=emb_model,
                    input=summaries_to_embed,
                )
                dense_vectors = _load_doc_summary_dense(dataset_id)
                for entry, emb_data in zip(entries, emb_response.data):
                    dense_vectors[entry["doc_id"]] = emb_data.embedding
                _save_doc_summary_dense(dataset_id, dense_vectors)
        except Exception:
            pass  # dense embedding failure is non-fatal

    return len(entries)


def _cosine_similarity(a: list, b: list) -> float:
    """Compute cosine similarity between two float vectors."""
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _query_doc_summaries(dataset_id: str, question: str, top_k: int) -> List[dict]:
    """Query the document summary vector index.

    Uses sparse cosine similarity.  If dense embeddings are available and
    enabled, fuses sparse + dense scores via weighted sum:
    ``final = DENSE_WEIGHT * dense_score + SPARSE_WEIGHT * sparse_score``.

    Returns:
        List of dicts ``[{doc_id, doc_name, summary, distance}, ...]``,
        sorted by distance descending.
    """
    question = (question or "").strip()
    if not question:
        return []
    with _LOCAL_VECTOR_INDEX_LOCK:
        index_payload = _load_doc_summary_index(dataset_id)
    dim = int(index_payload.get("dim") or _vector_dim())
    query_vector = _sparse_vector_from_text(question, dim)

    summaries = index_payload.get("summaries", [])
    if not summaries:
        return []

    # ── Sparse scoring ──
    sparse_scores: dict = {}  # doc_id -> score
    if query_vector:
        for item in summaries:
            row_vector = _unpack_sparse_vector(item.get("vector"))
            if not row_vector:
                continue
            cosine = _sparse_dot(query_vector, row_vector)
            score = max(0.0, min(1.0, (cosine + 1.0) * 0.5))
            if score > 0:
                doc_id = str(item.get("doc_id") or "")
                sparse_scores[doc_id] = max(sparse_scores.get(doc_id, 0.0), score)

    # ── Dense scoring (optional) ──
    dense_scores: dict = {}  # doc_id -> score
    dense_weight = _parse_float_env("TWO_STAGE_DENSE_WEIGHT", 0.7, min_value=0.0)
    sparse_weight = _parse_float_env("TWO_STAGE_SPARSE_WEIGHT", 0.3, min_value=0.0)
    if _two_stage_doc_dense_enabled():
        try:
            dense_vectors = _load_doc_summary_dense(dataset_id)
            if dense_vectors:
                embed_provider = _resolve_provider_for("embedding")
                api_key, base_url = _resolve_provider_credentials(embed_provider)
                if api_key:
                    emb_model = os.getenv("LOCAL_RAG_EMBEDDING_MODEL") or "BAAI/bge-m3"
                    embedding_client = _get_openai_client(embed_provider, emb_model, api_key, base_url, 30.0)
                    emb_response = embedding_client.embeddings.create(
                        model=emb_model,
                        input=[question],
                    )
                    query_emb = emb_response.data[0].embedding
                    for item in summaries:
                        doc_id = str(item.get("doc_id") or "")
                        doc_emb = dense_vectors.get(doc_id)
                        if doc_emb and query_emb:
                            dense_scores[doc_id] = max(0.0, _cosine_similarity(query_emb, doc_emb))
        except Exception:
            pass  # dense failure → fall through to sparse-only

    # ── Score fusion ──
    scored = []
    seen_ids = set()
    for item in summaries:
        doc_id = str(item.get("doc_id") or "")
        if doc_id in seen_ids:
            continue
        seen_ids.add(doc_id)

        sparse_s = sparse_scores.get(doc_id, 0.0)
        dense_s = dense_scores.get(doc_id, 0.0)

        if dense_scores:
            # Both sparse and dense available → weighted fusion
            final_score = dense_weight * dense_s + sparse_weight * sparse_s
        else:
            # Sparse only
            final_score = sparse_s

        if final_score <= 0:
            continue
        scored.append({
            "doc_id": doc_id,
            "doc_name": str(item.get("doc_name") or ""),
            "summary": str(item.get("summary") or ""),
            "distance": final_score,
        })

    scored.sort(key=lambda x: float(x.get("distance") or 0.0), reverse=True)
    return scored[:max(1, top_k)]


def _remove_doc_summaries_by_doc_ids(dataset_id: str, doc_ids: set) -> None:
    """Remove all document summary entries for the given *doc_ids*."""
    if not doc_ids:
        return
    with _LOCAL_VECTOR_INDEX_LOCK:
        index_payload = _load_doc_summary_index(dataset_id)
        summaries = index_payload.get("summaries", [])
        index_payload["summaries"] = [
            s for s in summaries
            if str(s.get("doc_id") or "") not in doc_ids
        ]
        _save_doc_summary_index(dataset_id, index_payload)
    # Also clean up dense embedding cache
    if dataset_id in _DOC_SUMMARY_DENSE_CACHE:
        dense = _DOC_SUMMARY_DENSE_CACHE[dataset_id]
        for doc_id in doc_ids:
            dense.pop(doc_id, None)
        _save_doc_summary_dense(dataset_id, dense)


def _query_rag_chunks(rag, question: str, top_k: int) -> List[dict]:
    if not rag or not getattr(rag, "chunks_vdb", None):
        return []
    try:
        return _run_async(rag.chunks_vdb.query(question, top_k=top_k)) or []
    except Exception:
        return []


def _load_chunk_records(rag, chunk_ids: List[str]) -> List[dict]:
    if not rag or not getattr(rag, "text_chunks", None) or not chunk_ids:
        return []
    try:
        records = _run_async(rag.text_chunks.get_by_ids(chunk_ids)) or []
        return records if isinstance(records, list) else []
    except Exception:
        return []


def _match_doc_by_chunk_content(chunk_text: str, docs: List[dict], doc_text_map: Dict[str, str]) -> Optional[dict]:
    probe = (chunk_text or "").strip()
    if not probe:
        return None
    snippet = probe[:240].lower()
    if snippet:
        for doc in docs:
            doc_id = str(doc.get("id") or "")
            if snippet and snippet in doc_text_map.get(doc_id, ""):
                return doc
    probe_tokens = set(_tokenize(probe[:1200]))
    if not probe_tokens:
        return None
    best_doc = None
    best_score = 0
    for doc in docs:
        doc_id = str(doc.get("id") or "")
        doc_tokens = set(_tokenize(doc_text_map.get(doc_id, "")[:1200]))
        score = len(probe_tokens & doc_tokens)
        if score > best_score:
            best_score = score
            best_doc = doc
    return best_doc if best_score > 0 else None


def _count_chunks(text: str) -> int:
    words = _tokenize(text)
    if not words:
        return 0
    return max(1, (len(words) + 299) // 300)


def _tokenize_for_chunking(text: str) -> List[str]:
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        return enc.encode(text)
    except Exception:
        return re.findall(r"[\u4e00-\u9fffA-Za-z0-9]+", (text or "").lower())


def _decode_tokens_for_chunking(tokens: List[int]) -> str:
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        return enc.decode(tokens)
    except Exception:
        return " ".join(str(t) for t in tokens)


def _extract_chunk_texts(text: str, rag=None) -> List[str]:
    if not text:
        return []
    rag_default_overlap = int(getattr(rag, "chunk_overlap_token_size", 100) or 100) if rag else 100
    rag_default_size = int(getattr(rag, "chunk_token_size", 1200) or 1200) if rag else 1200
    chunk_overlap = _parse_int_env("LOCAL_RAG_CHUNK_OVERLAP_TOKENS", rag_default_overlap, min_value=0)
    chunk_size = _parse_int_env("LOCAL_RAG_CHUNK_TOKEN_SIZE", rag_default_size, min_value=50)
    tiktoken_model = getattr(rag, "tiktoken_model_name", "gpt-4o-mini") if rag else "gpt-4o-mini"
    if chunk_overlap >= chunk_size:
        chunk_overlap = max(0, chunk_size - 1)
    if rag and callable(getattr(rag, "chunking_func", None)):
        try:
            chunk_items = rag.chunking_func(
                text,
                chunk_overlap,
                chunk_size,
                tiktoken_model,
            )
            chunks = []
            for item in chunk_items or []:
                if isinstance(item, dict):
                    content = (item.get("content") or "").strip()
                    if content:
                        chunks.append(content)
            if chunks:
                return chunks
        except Exception:
            pass
    tokens = _tokenize_for_chunking(text)
    if not tokens:
        return []
    chunk_step = max(1, chunk_size - chunk_overlap)
    chunks = []
    for i in range(0, len(tokens), chunk_step):
        chunk_tokens = tokens[i : i + chunk_size]
        chunk_content = _decode_tokens_for_chunking(chunk_tokens).strip()
        if chunk_content:
            chunks.append(chunk_content)
    return chunks


def _dataset_stats(dataset_id: str) -> Tuple[int, int]:
    docs = _read_docs(dataset_id)
    parsed = [d for d in docs if d.get("status") == "1" and int(d.get("chunk_count") or 0) > 0]
    doc_count = len(docs)
    chunk_count = sum(int(d.get("chunk_count") or 0) for d in parsed)
    return doc_count, chunk_count


def _normalize_provider(provider_id: str) -> str:
    pid = (provider_id or "").strip().lower()
    return pid if pid in RAG_PROVIDER_ENV_MAP else ""


def _resolve_provider_for(kind: str) -> str:
    if kind == "embedding":
        provider = _normalize_provider(os.getenv("RAG_EMBEDDING_PROVIDER", ""))
        if provider:
            return provider
        if os.getenv("SILICONFLOW_API_KEY") or os.getenv("DASHSCOPE_API_KEY"):
            return "siliconflow"
        if os.getenv("OPENAI_API_KEY"):
            return "openai"
        return "openai"
    provider = _normalize_provider(os.getenv("RAG_CHAT_PROVIDER", ""))
    if provider:
        return provider
    if os.getenv("SILICONFLOW_API_KEY") or os.getenv("DASHSCOPE_API_KEY"):
        return "siliconflow"
    if os.getenv("OPENAI_API_KEY"):
        return "openai"
    return "openai"


def _resolve_provider_credentials(provider_id: str) -> Tuple[str, str]:
    pid = _normalize_provider(provider_id)
    key_name, base_name = RAG_PROVIDER_ENV_MAP.get(pid, ("", ""))
    api_key = (os.getenv(key_name) or "").strip() if key_name else ""
    base_url = (os.getenv(base_name) or "").strip() if base_name else ""
    if api_key:
        return api_key, base_url
    fallback_key = (os.getenv("SILICONFLOW_API_KEY") or os.getenv("DASHSCOPE_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
    fallback_base = (os.getenv("SILICONFLOW_BASE_URL") or os.getenv("DASHSCOPE_BASE_URL") or os.getenv("OPENAI_API_BASE") or "").strip()
    return fallback_key, fallback_base


def _chat_timeout_seconds() -> float:
    raw = (os.getenv("LOCAL_RAG_CHAT_TIMEOUT_SEC") or "60").strip()
    try:
        value = float(raw)
        if value <= 0:
            return 60.0
        return value
    except Exception:
        return 60.0


def _chat_timeout_rag_seconds() -> float:
    fallback = _chat_timeout_seconds()
    return _parse_float_env("LOCAL_RAG_CHAT_TIMEOUT_RAG_SEC", fallback, min_value=1.0)


def _chat_timeout_smalltalk_seconds() -> float:
    fallback = min(_chat_timeout_rag_seconds(), 30.0)
    return _parse_float_env("LOCAL_RAG_CHAT_TIMEOUT_SMALLTALK_SEC", fallback, min_value=1.0)


def _frontend_chat_timeout_ms_rag() -> int:
    default_ms = int((_chat_timeout_rag_seconds() + 8.0) * 1000)
    return _parse_int_env("LOCAL_RAG_FRONTEND_TIMEOUT_RAG_MS", default_ms, min_value=1000)


def _frontend_chat_timeout_ms_smalltalk() -> int:
    default_ms = int((_chat_timeout_smalltalk_seconds() + 5.0) * 1000)
    return _parse_int_env("LOCAL_RAG_FRONTEND_TIMEOUT_SMALLTALK_MS", default_ms, min_value=1000)


def get_chat_runtime_config() -> dict:
    return {
        "backend_timeout_sec": {
            "rag": _chat_timeout_rag_seconds(),
            "smalltalk": _chat_timeout_smalltalk_seconds(),
        },
        "frontend_timeout_ms": {
            "rag": _frontend_chat_timeout_ms_rag(),
            "smalltalk": _frontend_chat_timeout_ms_smalltalk(),
        },
    }


def _openai_client_cache_key(provider_id: str, model: str, api_key: str, base_url: str, timeout_sec: float) -> Tuple[str, str, str, str, float]:
    key_hash = hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:16]
    return (
        str(provider_id or "").strip().lower(),
        str(model or "").strip(),
        key_hash,
        str(base_url or "").strip(),
        round(float(timeout_sec), 3),
    )


def _get_openai_client(provider_id: str, model: str, api_key: str, base_url: str, timeout_sec: float) -> OpenAI:
    cache_key = _openai_client_cache_key(provider_id, model, api_key, base_url, timeout_sec)
    with _OPENAI_CLIENT_CACHE_LOCK:
        client = _OPENAI_CLIENT_CACHE.get(cache_key)
        if client:
            return client
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout_sec, max_retries=0)
        _OPENAI_CLIENT_CACHE[cache_key] = client
        max_size = _parse_int_env("LOCAL_RAG_OPENAI_CLIENT_CACHE_SIZE", 16, min_value=1)
        while len(_OPENAI_CLIENT_CACHE) > max_size:
            oldest_key = next(iter(_OPENAI_CLIENT_CACHE))
            if oldest_key == cache_key:
                break
            _OPENAI_CLIENT_CACHE.pop(oldest_key, None)
        return client


def _parse_csv_env(name: str, defaults: List[str]) -> List[str]:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return defaults
    values = [item.strip() for item in raw.split(",")]
    return [item for item in values if item]


def _classify_chat_intent(question: str) -> dict:
    raw = (question or "").strip()
    if not raw:
        return {"intent": "smalltalk", "smalltalk_score": 3.0, "rag_score": 0.0}
    normalized = re.sub(r"\s+", "", raw.lower())
    rag_signals = _parse_csv_env(
        "LOCAL_RAG_INTENT_RAG_SIGNALS",
        ["知识库", "rag", "检索", "引用", "文献", "论文", "参考资料", "来源", "出处", "根据资料", "数据", "实验", "机理", "参数", "配方", "对比", "结论"],
    )
    smalltalk_signals = _parse_csv_env(
        "LOCAL_RAG_INTENT_SMALLTALK_SIGNALS",
        [
            "你好", "您好", "哈喽", "嗨", "在吗", "早上好", "中午好", "下午好",
            "晚上好", "hi", "hello", "hey", "thanks", "thankyou", "谢谢", "多谢",
            "再见", "拜拜",
            # Conversation continuations (NOT new RAG queries):
            "详细说说", "继续说", "接着说", "然后呢", "具体点", "详细点", "还有呢",
        ],
    )
    rag_weight = _parse_float_env("LOCAL_RAG_INTENT_RAG_SIGNAL_WEIGHT", 1.2, min_value=0.1)
    smalltalk_weight = _parse_float_env("LOCAL_RAG_INTENT_SMALLTALK_SIGNAL_WEIGHT", 1.2, min_value=0.1)
    rag_score = sum(rag_weight for key in rag_signals if key and key in normalized)
    smalltalk_score = sum(smalltalk_weight for key in smalltalk_signals if key and key in normalized)
    if re.fullmatch(r"[?？!！~。\s]+", raw):
        smalltalk_score += 2.4

    # ── Short / ambiguous input guard ──────────────────────────────────────
    # Very short inputs with no clear RAG signals should NOT trigger retrieval.
    # Examples: "1", "ok", "好的", "嗯", "a", "什么", "继续", "详细说说", "然后呢"
    # Without this guard, the agent receives an ambiguous short query plus
    # conversation history and hallucinates a continuation of the old topic.
    #
    # Safety: we exclude patterns that are legitimate short questions:
    #   "什么是X", "X是什么", "如何X", "怎么X", "为什么X"
    _has_question_word = bool(
        re.search(r"(什么是|是什么|如何|怎么|为什么|区别|对比|vs\.?)", normalized)
    )
    short_ambiguous = (
        not _has_question_word                              # don't block real questions
        and (
            len(normalized) <= 3                            # ≤3 Chinese chars: 好的, 嗯, 是的
            or re.fullmatch(r"\d+", normalized)             # pure digits: "1", "123"
            or re.fullmatch(r"[a-z]{1,3}", normalized)      # 1-3 letters: "a", "ok", "yes"
        )
    )
    if short_ambiguous and rag_score == 0 and smalltalk_score == 0:
        smalltalk_score += 1.8  # Push just above the "ambiguous → rag" default
    # ── End short / ambiguous guard ────────────────────────────────────────

    if len(normalized) >= 12:
        rag_score += 0.6
    if any(token in normalized for token in ["怎么", "如何", "为什么", "区别", "原理", "步骤", "方案"]):
        rag_score += 0.8
    if smalltalk_score > 0 and rag_score == 0 and len(normalized) <= 20:
        return {"intent": "smalltalk", "smalltalk_score": smalltalk_score, "rag_score": rag_score}
    rag_threshold = _parse_float_env("LOCAL_RAG_INTENT_RAG_THRESHOLD", 1.6, min_value=0.0)
    smalltalk_threshold = _parse_float_env("LOCAL_RAG_INTENT_SMALLTALK_THRESHOLD", 1.6, min_value=0.0)
    margin = _parse_float_env("LOCAL_RAG_INTENT_DECISION_MARGIN", 0.4, min_value=0.0)
    if rag_score >= rag_threshold and rag_score >= smalltalk_score + margin:
        intent = "rag"
    elif smalltalk_score >= smalltalk_threshold and smalltalk_score > rag_score:
        intent = "smalltalk"
    else:
        intent = "rag"
    return {"intent": intent, "smalltalk_score": smalltalk_score, "rag_score": rag_score}


def _classify_rag_mode(question: str) -> dict:
    """Determine the best RAG retrieval mode for a question via QueryRouter.

    Called after ``_classify_chat_intent`` confirms the query needs RAG.

    Returns a dict with keys ``mode``, ``confidence``, ``reasoning``, ``source``,
    plus a normalized ``mode`` suitable for MiniRAG's QueryParam.
    """
    router_enabled = _parse_bool_env("LOCAL_RAG_ROUTER_ENABLED", True)
    if not router_enabled:
        return {"mode": "naive", "confidence": 0.0, "reasoning": "router disabled", "source": "fallback"}

    try:
        router = _get_query_router()
        if router is None:
            return {"mode": "naive", "confidence": 0.0, "reasoning": "router unavailable", "source": "fallback"}
        decision = router.route(question)
        return decision.as_dict()
    except Exception:
        _CHAT_TRACE_LOGGER.warning("QueryRouter failed, falling back to naive mode", exc_info=True)
        return {"mode": "naive", "confidence": 0.0, "reasoning": "router error", "source": "fallback"}


def _parse_int_env(name: str, default: int, min_value: int = 0) -> int:
    raw = (os.getenv(name) or "").strip()
    try:
        value = int(raw)
    except Exception:
        return default
    return max(min_value, value)


def _parse_float_env(name: str, default: float, min_value: float = 0.0) -> float:
    raw = (os.getenv(name) or "").strip()
    try:
        value = float(raw)
    except Exception:
        return default
    return max(min_value, value)


def _rag_similarity_threshold() -> float:
    return _parse_float_env("LOCAL_RAG_SIMILARITY_THRESHOLD", 0.35, min_value=0.0)


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _mini_query_enabled() -> bool:
    return (os.getenv("LOCAL_RAG_MINI_QUERY_ENABLED") or "0").strip().lower() in {"1", "true", "yes", "on"}


# ── Two-Stage Retrieval ──────────────────────────────────────────────────

def _two_stage_retrieval_enabled() -> bool:
    """Whether document-level summary coarse filtering is enabled."""
    return _parse_bool_env("TWO_STAGE_RETRIEVAL_ENABLED", False)


def _two_stage_doc_candidate_count() -> int:
    """Number of top document summaries to select in stage 1 before fine-grained chunk search."""
    return _parse_int_env("TWO_STAGE_DOC_CANDIDATE_COUNT", 20, min_value=1)


def _two_stage_summary_max_tokens() -> int:
    """Max output tokens for document LLM summary generation."""
    return _parse_int_env("TWO_STAGE_DOC_SUMMARY_MAX_TOKENS", 500, min_value=64)


def _two_stage_summary_temperature() -> float:
    """Temperature for document summary generation."""
    return _parse_float_env("TWO_STAGE_DOC_SUMMARY_TEMPERATURE", 0.3, min_value=0.0)


def _two_stage_doc_min_score() -> float:
    """Minimum similarity score for a doc summary to be considered a candidate."""
    return _parse_float_env("TWO_STAGE_DOC_MIN_SCORE", 0.12, min_value=0.0)


def _two_stage_doc_dense_enabled() -> bool:
    """Whether to use dense embeddings for doc summary retrieval (sparse+dense fusion)."""
    return _parse_bool_env("TWO_STAGE_DOC_DENSE_ENABLED", False)


def _retrieval_mode() -> str:
    mode = (os.getenv("LOCAL_RAG_RETRIEVAL_MODE") or "strict").strip().lower()
    if mode == "strict":
        return "strict"
    return "fallback"


def _is_rate_limit_error(err: Exception) -> bool:
    msg = str(err).lower()
    return "429" in msg or "rate limit" in msg or "tpm limit" in msg


def _run_with_timeout(func, timeout_sec, *args, **kwargs):
    result = [None]
    error = [None]

    def target():
        try:
            result[0] = func(*args, **kwargs)
        except Exception as e:
            error[0] = e

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout=timeout_sec)
    if thread.is_alive():
        raise TimeoutError(f"Operation timed out after {timeout_sec} seconds")
    if error[0]:
        raise error[0]
    return result[0]


def _insert_with_retry(rag, text: str):
    max_retries = _parse_int_env("LOCAL_RAG_INSERT_MAX_RETRIES", 4, min_value=0)
    base_sleep_sec = _parse_float_env("LOCAL_RAG_INSERT_BACKOFF_SEC", 1.5, min_value=0.1)
    max_sleep_sec = _parse_float_env("LOCAL_RAG_INSERT_MAX_BACKOFF_SEC", 20.0, min_value=0.5)
    insert_timeout_sec = _parse_float_env("LOCAL_RAG_INSERT_TIMEOUT_SEC", 60.0, min_value=5.0)

    class TimeoutError(Exception):
        pass

    for attempt in range(max_retries + 1):
        try:
            _run_with_timeout(rag.insert, insert_timeout_sec, text)
            return
        except TimeoutError:
            if attempt >= max_retries:
                raise
            sleep_sec = min(max_sleep_sec, base_sleep_sec * (2 ** attempt))
            time.sleep(sleep_sec)
        except Exception as e:
            if attempt >= max_retries or not _is_rate_limit_error(e):
                raise
            sleep_sec = min(max_sleep_sec, base_sleep_sec * (2 ** attempt))
            time.sleep(sleep_sec)


def _load_minirag_modules():
    global _MINIRAG_MODULES
    if _MINIRAG_MODULES is not None:
        return _MINIRAG_MODULES
    import importlib
    import sys

    candidates = [
        "minirag",
        "RAGCrawler.minirag",
        "knowledge_qa_system.minirag",
    ]
    for pkg in candidates:
        try:
            core = importlib.import_module(pkg)
            if pkg != "minirag":
                sys.modules.setdefault("minirag", core)
            llm_openai = importlib.import_module("minirag.llm.openai" if pkg != "minirag" else f"{pkg}.llm.openai")
            utils_mod = importlib.import_module("minirag.utils" if pkg != "minirag" else f"{pkg}.utils")
            _MINIRAG_MODULES = (
                getattr(core, "MiniRAG"),
                getattr(core, "QueryParam"),
                getattr(llm_openai, "openai_complete"),
                getattr(llm_openai, "openai_embed"),
                getattr(utils_mod, "EmbeddingFunc"),
            )
            return _MINIRAG_MODULES
        except Exception:
            continue
    _MINIRAG_MODULES = (None, None, None, None, None)
    return _MINIRAG_MODULES


def _get_minirag(dataset_id: str):
    if dataset_id in _MINIRAG_CACHE:
        return _MINIRAG_CACHE[dataset_id]
    if os.getenv("MINIRAG_ENABLED", "1") not in {"1", "true", "True"}:
        _MINIRAG_CACHE[dataset_id] = None
        return None
    MiniRAG, _, openai_complete, openai_embed, EmbeddingFunc = _load_minirag_modules()
    if not MiniRAG:
        _MINIRAG_CACHE[dataset_id] = None
        return None
    embedding_provider = _resolve_provider_for("embedding")
    api_key, base_url = _resolve_provider_credentials(embedding_provider)
    llm_model = os.getenv("LOCAL_RAG_CHAT_MODEL") or os.getenv("DASHSCOPE_MODEL") or "THUDM/GLM-4-9B-0414"
    emb_model = os.getenv("LOCAL_RAG_EMBEDDING_MODEL") or os.getenv("OPENAI_EMBEDDING_MODEL") or "BAAI/bge-m3"
    if not api_key:
        _MINIRAG_CACHE[dataset_id] = None
        return None
    if not emb_model:
        _MINIRAG_CACHE[dataset_id] = None
        return None
    entity_extract_max_gleaning = _parse_int_env("LOCAL_RAG_MINIRAG_ENTITY_GLEANING", 0, min_value=0)
    llm_model_max_async = _parse_int_env("LOCAL_RAG_MINIRAG_LLM_MAX_ASYNC", 4, min_value=1)
    embedding_func_max_async = _parse_int_env("LOCAL_RAG_MINIRAG_EMBED_MAX_ASYNC", 4, min_value=1)
    embedding_batch_num = _parse_int_env("LOCAL_RAG_MINIRAG_EMBED_BATCH_NUM", 16, min_value=1)
    max_parallel_insert = _parse_int_env("LOCAL_RAG_MINIRAG_MAX_PARALLEL_INSERT", 1, min_value=1)
    enable_llm_cache = _parse_bool_env("LOCAL_RAG_MINIRAG_ENABLE_LLM_CACHE", True)
    enable_chunk_keywords = _parse_bool_env("LOCAL_RAG_CHUNK_KEYWORDS_ENABLED", False)
    chunk_keyword_method = (os.getenv("LOCAL_RAG_CHUNK_KEYWORD_METHOD") or "tfidf").strip()
    chunk_keyword_max_count = _parse_int_env("LOCAL_RAG_CHUNK_KEYWORD_MAX_COUNT", 10, min_value=3)
    try:
        working_dir = os.path.join(LOCAL_RAG_ROOT, "minirag_cache", dataset_id)
        os.makedirs(working_dir, exist_ok=True)

        # ── Qdrant vector DB config ─────────────────────────────────
        qdrant_kwargs: dict = {}
        qdrant_host = os.getenv("QDRANT_HOST", "").strip()
        qdrant_port = os.getenv("QDRANT_PORT", "").strip()
        qdrant_local = os.getenv("QDRANT_LOCAL_PATH", "").strip()
        if qdrant_local:
            qdrant_kwargs["local_path"] = qdrant_local
        elif qdrant_host:
            qdrant_kwargs["host"] = qdrant_host
            if qdrant_port:
                qdrant_kwargs["port"] = int(qdrant_port)
        else:
            # Default: local file-based Qdrant in the working directory
            qdrant_kwargs["local_path"] = os.path.join(working_dir, "qdrant")

        rag = MiniRAG(
            working_dir=working_dir,
            llm_model_func=openai_complete,
            llm_model_name=llm_model,
            llm_model_kwargs={"base_url": base_url, "api_key": api_key},
            llm_model_max_async=llm_model_max_async,
            entity_extract_max_gleaning=entity_extract_max_gleaning,
            embedding_func_max_async=embedding_func_max_async,
            embedding_batch_num=embedding_batch_num,
            max_parallel_insert=max_parallel_insert,
            enable_llm_cache=enable_llm_cache,
            enable_chunk_keywords=enable_chunk_keywords,
            chunk_keyword_method=chunk_keyword_method,
            chunk_keyword_max_count=chunk_keyword_max_count,
            vector_db_storage_cls_kwargs=qdrant_kwargs,
            embedding_func=EmbeddingFunc(
                embedding_dim=int(os.getenv("OPENAI_EMBEDDING_DIM", "1024")),
                max_token_size=8192,
                func=lambda texts: openai_embed(
                    texts, model=emb_model, base_url=base_url, api_key=api_key
                ),
            ),
        )
        _MINIRAG_CACHE[dataset_id] = rag
        return rag
    except Exception:
        _MINIRAG_CACHE[dataset_id] = None
        return None


def _get_hybrid_retriever(dataset_id: str) -> "Optional[HybridRetriever]":  # noqa: F821
    """Get or build a :class:`HybridRetriever` for *dataset_id*.

    Returns ``None`` when hybrid search is disabled via ``HYBRID_ENABLED``
    env var or when the module cannot be imported.
    """
    if _HYBRID_IMPORT_FAILED or HybridRetriever is None:
        return None
    if dataset_id in _HYBRID_RETRIEVER_CACHE:
        return _HYBRID_RETRIEVER_CACHE[dataset_id]

    ret = create_retriever_from_env()
    if ret is None:
        _HYBRID_RETRIEVER_CACHE[dataset_id] = None
        return None

    # Build BM25 index from all chunk texts in the dataset
    rag = _get_minirag(dataset_id)
    if not rag:
        _HYBRID_RETRIEVER_CACHE[dataset_id] = None
        return None

    try:
        # Collect all chunk-id → text from MiniRAG storage
        chunk_texts: dict = {}
        # Try text_chunks KV storage first
        text_chunks_db = getattr(rag, "text_chunks", None)
        if text_chunks_db is not None:
            import asyncio as _asyncio
            try:
                all_keys = _run_async(text_chunks_db.all_keys()) or []
            except Exception:
                all_keys = []
            if all_keys:
                records = _run_async(text_chunks_db.get_by_ids(all_keys[:50000])) or []
                for key, rec in zip(all_keys, records):
                    if isinstance(rec, dict):
                        txt = (rec.get("content") or "").strip()
                        if txt:
                            chunk_texts[key] = txt
    except Exception:
        pass

    if chunk_texts:
        ret.index_chunks(chunk_texts)

    # Load persisted keyword index if available
    try:
        keyword_index_db = getattr(rag, "chunk_keyword_index", None)
        if keyword_index_db is not None:
            kw_index = _run_async(keyword_index_db.get_by_id("__index__"))
            if isinstance(kw_index, dict) and kw_index:
                ret.load_keyword_index(kw_index)
    except Exception:
        pass

    _HYBRID_RETRIEVER_CACHE[dataset_id] = ret
    return ret


def _invalidate_hybrid_cache(dataset_id: str = None) -> None:
    """Clear cached hybrid retrievers so they are rebuilt on next query."""
    if dataset_id:
        _HYBRID_RETRIEVER_CACHE.pop(dataset_id, None)
        _CHUNK_MAP_CACHE.pop(dataset_id, None)
    else:
        _HYBRID_RETRIEVER_CACHE.clear()
        _CHUNK_MAP_CACHE.clear()


def _get_reranker() -> "Optional[Reranker]":  # noqa: F821
    """Get or create the global :class:`Reranker` instance.

    Returns ``None`` when no rerank model is configured or disabled.
    """
    if _RERANK_IMPORT_FAILED or Reranker is None:
        return None
    cache_key = "__global__"
    if cache_key in _RERANKER_CACHE:
        return _RERANKER_CACHE[cache_key]
    reranker = create_reranker_from_env()
    _RERANKER_CACHE[cache_key] = reranker
    return reranker


def _invalidate_reranker_cache() -> None:
    """Clear cached reranker (e.g. after model config change)."""
    _RERANKER_CACHE.clear()


def _check_parsing_ready() -> Tuple[bool, str]:
    return True, ""


def _load_datasets() -> List[dict]:
    return _load_json(DATASETS_FILE, [])


def _save_datasets(datasets: List[dict]):
    _save_json(DATASETS_FILE, datasets)


def _load_chats() -> List[dict]:
    """Load all chats from PostgreSQL (with lazy auto-migration from JSON)."""
    _migrate_chats_from_json()
    conn = _get_db_conn()
    try:
        rows = conn.execute(
            "SELECT id, name, description, dataset_ids, create_time_ms, prompt_json "
            "FROM chats ORDER BY create_time_ms DESC"
        ).fetchall()
        return [_chat_row_to_dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


def _save_chats(chats: List[dict]):
    """Upsert a list of chat dicts into PostgreSQL (used for compatibility)."""
    if not chats:
        return
    conn = _get_db_conn()
    try:
        for chat in chats:
            conn.execute(
                "INSERT INTO chats(id, name, description, dataset_ids, create_time_ms, prompt_json) "
                "VALUES(%s, %s, %s, %s, %s, %s) "
                "ON CONFLICT(id) DO UPDATE SET "
                "  name=excluded.name, description=excluded.description, "
                "  dataset_ids=excluded.dataset_ids, create_time_ms=excluded.create_time_ms, "
                "  prompt_json=excluded.prompt_json",
                (
                    chat.get("id", _new_id()),
                    str(chat.get("name") or ""),
                    str(chat.get("description") or ""),
                    json.dumps(chat.get("dataset_ids") or [], ensure_ascii=False),
                    int(chat.get("create_time") or 0),
                    json.dumps(chat.get("prompt") or {}, ensure_ascii=False),
                ),
            )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def _load_sessions() -> Dict[str, List[dict]]:
    """Load sessions from PostgreSQL (compatibility wrapper)."""
    conn = _get_db_conn()
    try:
        rows = conn.execute(
            "SELECT chat_id, session_id, updated_at_ms FROM chat_sessions"
        ).fetchall()
        result = {}
        for r in rows:
            result[r["chat_id"]] = [{
                "id": r["session_id"],
                "name": "Session",
                "create_time": int(r["updated_at_ms"] or 0),
            }]
        return result
    except Exception:
        return {}
    finally:
        conn.close()


def _save_sessions(sessions: Dict[str, List[dict]]):
    """Upsert sessions into PostgreSQL (compatibility wrapper)."""
    if not sessions:
        return
    conn = _get_db_conn()
    try:
        for chat_id, items in sessions.items():
            if not items:
                continue
            newest = max(items, key=lambda x: int(x.get("create_time") or 0))
            conn.execute(
                "INSERT INTO chat_sessions(chat_id, session_id, updated_at_ms) "
                "VALUES(%s, %s, %s) ON CONFLICT(chat_id) DO UPDATE SET "
                "session_id=excluded.session_id, updated_at_ms=excluded.updated_at_ms",
                (
                    str(chat_id),
                    str(newest.get("id") or _new_id()),
                    int(newest.get("create_time") or _now_ms()),
                ),
            )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def create_dataset(name):
    datasets = _load_datasets()
    dataset_id = _new_id()
    item = {
        "id": dataset_id,
        "name": (name or "").strip() or "未命名知识库",
        "create_time": _now_ms(),
        "status": "1",
    }
    datasets.append(item)
    _save_datasets(datasets)
    os.makedirs(_doc_store_dir(dataset_id), exist_ok=True)
    _write_docs(dataset_id, [])
    return dataset_id


def _save_uploaded_file(dataset_id: str, filename: str, content: bytes) -> dict:
    docs = _read_docs(dataset_id)
    doc_id = _new_id()
    safe_name = _safe_name(filename)
    ext = os.path.splitext(safe_name)[1].lower()
    if ext not in DOC_EXTS:
        ext = ".bin"
    stored_name = f"{doc_id}{ext}"
    full_path = os.path.join(_doc_store_dir(dataset_id), stored_name)
    os.makedirs(_doc_store_dir(dataset_id), exist_ok=True)
    with open(full_path, "wb") as f:
        f.write(content)
    text = _extract_text_from_bytes(safe_name, content)
    doc_item = {
        "id": doc_id,
        "name": safe_name,
        "size": len(content),
        "create_time": _now_ms(),
        "status": "0",
        "run": "PENDING",
        "path": full_path,
        "chunk_count": 0,
        "text_preview": (text or "")[:2000],
    }
    docs.append(doc_item)
    _write_docs(dataset_id, docs)
    return doc_item


def upload_file_to_dataset(dataset_id, file_storage):
    datasets = _load_datasets()
    if not any(d.get("id") == dataset_id for d in datasets):
        return {"code": -1, "message": "知识库不存在"}
    filename = file_storage.filename or f"upload_{_new_id()}.bin"
    content = file_storage.read()
    doc_item = _save_uploaded_file(dataset_id, filename, content)
    return {"code": 0, "data": [doc_item]}


def upload_local_file_to_dataset(dataset_id, file_path):
    datasets = _load_datasets()
    if not any(d.get("id") == dataset_id for d in datasets):
        return {"code": -1, "message": "知识库不存在"}
    filename = os.path.basename(file_path)
    with open(file_path, "rb") as f:
        content = f.read()
    doc_item = _save_uploaded_file(dataset_id, filename, content)
    return {"code": 0, "data": [doc_item]}


def get_datasets(page=1, page_size=100):
    datasets = _load_datasets()
    start = (max(page, 1) - 1) * page_size
    end = start + page_size
    items = []
    for ds in datasets:
        doc_count, chunk_count = _dataset_stats(ds.get("id"))
        one = dict(ds)
        one["document_count"] = doc_count
        one["chunk_count"] = chunk_count
        items.append(one)
    return {"code": 0, "data": items[start:end], "total": len(items)}


def get_dataset_documents(dataset_id, page=1, page_size=1000):
    docs = _read_docs(dataset_id)
    start = (max(page, 1) - 1) * page_size
    end = start + page_size
    return {"code": 0, "data": {"docs": docs[start:end], "total": len(docs)}}


def run_documents_parsing(dataset_id, doc_ids):
    docs = _read_docs(dataset_id)
    doc_id_set = set(doc_ids or [])
    target_docs = [doc for doc in docs if doc.get("id") in doc_id_set]
    batch_size = _parse_int_env("LOCAL_RAG_PARSE_BATCH_SIZE", 3, min_value=1)
    doc_interval_sec = _parse_float_env("LOCAL_RAG_PARSE_DOC_INTERVAL_SEC", 0.2, min_value=0.0)
    batch_interval_sec = _parse_float_env("LOCAL_RAG_PARSE_BATCH_INTERVAL_SEC", 2.0, min_value=0.0)
    success = 0
    failed = 0
    changed = False
    for doc in docs:
        if doc.get("id") not in doc_id_set:
            continue
        doc["run"] = "RUNNING"
        doc["progress"] = 1
        doc["parse_percent"] = 1
        doc["chunk_count"] = 0
        doc["chunk_done"] = 0
        doc["chunk_total"] = 0
        doc["vector_progress_percent"] = 0
        doc["vector_status"] = "PENDING"
        doc.pop("parse_error", None)
        doc.pop("parse_warning", None)
        changed = True
    if changed:
        _write_docs(dataset_id, docs)
    ready, reason = _check_parsing_ready()
    if not ready:
        changed = False
        for doc in docs:
            if doc.get("id") not in doc_id_set:
                continue
            doc["status"] = "0"
            doc["run"] = "FAILED"
            doc["progress"] = 0
            doc["parse_percent"] = 0
            doc["chunk_count"] = 0
            doc["chunk_done"] = 0
            doc["chunk_total"] = 0
            doc["vector_progress_percent"] = 0
            doc["vector_status"] = "FAILED"
            doc["parse_error"] = reason
            changed = True
        if changed:
            _write_docs(dataset_id, docs)
        return {"code": -1, "message": reason}
    rag = _get_minirag(dataset_id)
    total = len(target_docs)
    for idx, doc in enumerate(target_docs, start=1):
        try:
            doc["progress"] = 10
            doc["parse_percent"] = 10
            source_path = doc.get("path", "")
            source_ext = os.path.splitext(source_path)[1].lower()
            text = _extract_text_from_path(source_path)
            if not text:
                text = doc.get("text_preview", "")
            if not text:
                if source_ext == ".pdf":
                    raise ValueError("PDF未提取到可用文本，请安装并配置OCR依赖（pymupdf、pillow、pytesseract、Tesseract OCR）")
                raise ValueError("文档无可解析文本内容")
            doc["progress"] = 35
            doc["parse_percent"] = 35
            chunk_texts = _extract_chunk_texts(text, rag)
            chunk_count = len(chunk_texts)
            if chunk_count <= 0:
                raise ValueError("文档可提取文本为空，无法生成有效向量分块")
            local_vector_count, local_chunk_ids = _upsert_local_vector_chunks(dataset_id, doc, chunk_texts)
            doc["progress"] = 55
            doc["parse_percent"] = 55
            doc["chunk_total"] = chunk_count
            doc["chunk_done"] = 0
            doc["vector_status"] = "INDEXING"
            _write_docs(dataset_id, docs)
            persist_every_chunks = _parse_int_env("LOCAL_RAG_PROGRESS_PERSIST_EVERY_CHUNKS", 8, min_value=1)
            persist_every_sec = _parse_float_env("LOCAL_RAG_PROGRESS_PERSIST_EVERY_SEC", 0.6, min_value=0.0)
            last_persist_at = time.time()
            if rag:
                try:
                    inserted_chunk_ids = []
                    for chunk_idx, chunk_text in enumerate(chunk_texts, start=1):
                        inserted_chunk_ids.append(_chunk_hash_id(chunk_text))
                        _insert_with_retry(rag, chunk_text)
                        doc["chunk_done"] = chunk_idx
                        percent = int((chunk_idx * 100) / max(chunk_count, 1))
                        doc["progress"] = percent
                        doc["parse_percent"] = percent
                        doc["vector_progress_percent"] = percent
                        now_ts = time.time()
                        should_flush = (
                            chunk_idx == 1
                            or chunk_idx == chunk_count
                            or (chunk_idx % persist_every_chunks == 0)
                            or (persist_every_sec > 0 and (now_ts - last_persist_at) >= persist_every_sec)
                        )
                        if should_flush:
                            _write_docs(dataset_id, docs)
                            last_persist_at = now_ts
                    doc["rag_chunk_ids"] = list(dict.fromkeys(inserted_chunk_ids))
                    doc.pop("parse_warning", None)
                    doc["vector_progress_percent"] = 100
                    doc["vector_status"] = "INDEXED"
                except Exception as insert_error:
                    if local_vector_count > 0:
                        doc.pop("parse_warning", None)
                        doc["rag_chunk_ids"] = list(dict.fromkeys(local_chunk_ids))
                        doc["vector_progress_percent"] = 100
                        doc["vector_status"] = "INDEXED"
                    else:
                        doc["parse_warning"] = f"向量索引未写入: {insert_error}"
                        doc.pop("rag_chunk_ids", None)
                        doc["vector_progress_percent"] = 0
                        doc["vector_status"] = "FAILED"
            else:
                fallback_chunk_interval_sec = _parse_float_env("LOCAL_RAG_PARSE_CHUNK_INTERVAL_SEC", 0.02, min_value=0.0)
                for chunk_idx, _ in enumerate(chunk_texts, start=1):
                    doc["chunk_done"] = chunk_idx
                    percent = int((chunk_idx * 100) / max(chunk_count, 1))
                    doc["progress"] = percent
                    doc["parse_percent"] = percent
                    doc["vector_progress_percent"] = percent
                    now_ts = time.time()
                    should_flush = (
                        chunk_idx == 1
                        or chunk_idx == chunk_count
                        or (chunk_idx % persist_every_chunks == 0)
                        or (persist_every_sec > 0 and (now_ts - last_persist_at) >= persist_every_sec)
                    )
                    if should_flush:
                        _write_docs(dataset_id, docs)
                        last_persist_at = now_ts
                    if fallback_chunk_interval_sec > 0 and chunk_idx < chunk_count:
                        time.sleep(fallback_chunk_interval_sec)
                if local_vector_count > 0:
                    doc.pop("parse_warning", None)
                    doc["rag_chunk_ids"] = list(dict.fromkeys(local_chunk_ids))
                    doc["vector_progress_percent"] = 100
                    doc["vector_status"] = "INDEXED"
                else:
                    doc["parse_warning"] = "向量索引未写入: MiniRAG 不可用，且本地向量化失败"
                    doc.pop("rag_chunk_ids", None)
                    doc["vector_progress_percent"] = 0
                    doc["vector_status"] = "UNAVAILABLE"
            doc["chunk_count"] = chunk_count
            # Store fallback summary; LLM summaries generated concurrently below
            doc["summary"] = (text or "")[:500]
            doc["status"] = "1"
            doc["run"] = "DONE"
            doc["progress"] = 100
            doc["parse_percent"] = 100
            doc["chunk_done"] = chunk_count
            doc.pop("parse_error", None)
            success += 1
            _write_docs(dataset_id, docs)
        except Exception as e:
            _remove_local_vectors_by_doc_ids(dataset_id, {str(doc.get("id") or "")})
            doc["status"] = "0"
            doc["run"] = "FAILED"
            doc["progress"] = 0
            doc["parse_percent"] = 0
            doc["chunk_count"] = 0
            doc["chunk_done"] = 0
            doc["chunk_total"] = 0
            doc["vector_progress_percent"] = 0
            doc["vector_status"] = "FAILED"
            doc.pop("rag_chunk_ids", None)
            doc["parse_error"] = str(e)
            failed += 1
            _write_docs(dataset_id, docs)
        if idx < total and doc_interval_sec > 0:
            time.sleep(doc_interval_sec)
        if idx < total and idx % batch_size == 0 and batch_interval_sec > 0:
            time.sleep(batch_interval_sec)

    # ── Concurrent document summary generation ──
    if success > 0 and _two_stage_retrieval_enabled():
        # Collect docs that need LLM summaries (have sufficient text)
        docs_for_summary = []
        for doc in target_docs:
            if doc.get("status") != "1":
                continue
            doc_text = _extract_text_from_path(doc.get("path", "")) or doc.get("text_preview", "")
            if not doc_text:
                continue
            docs_for_summary.append({
                "doc_id": str(doc.get("id") or ""),
                "doc_name": str(doc.get("name") or ""),
                "text": doc_text,
            })

        if docs_for_summary:
            # Generate summaries concurrently via ThreadPoolExecutor
            from concurrent.futures import ThreadPoolExecutor, as_completed
            max_workers = min(
                _parse_int_env("TWO_STAGE_SUMMARY_MAX_WORKERS", 4, min_value=1),
                len(docs_for_summary),
            )
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                future_to_doc = {
                    executor.submit(
                        _generate_doc_summary, info["text"], info["doc_name"]
                    ): info["doc_id"]
                    for info in docs_for_summary
                }
                for future in as_completed(future_to_doc):
                    doc_id = future_to_doc[future]
                    try:
                        llm_summary = future.result()
                    except Exception:
                        llm_summary = ""
                    # Assign LLM summary back to the doc
                    for doc in target_docs:
                        if str(doc.get("id") or "") == doc_id:
                            if llm_summary:
                                doc["summary"] = llm_summary
                            break

        # Rewrite docs with updated summaries
        _write_docs(dataset_id, docs)

    # ── Batch upsert doc summaries into summary vector index ──
    if success > 0 and _two_stage_retrieval_enabled():
        summary_docs = []
        for doc in target_docs:
            if doc.get("status") == "1" and doc.get("summary"):
                summary_docs.append({
                    "doc_id": str(doc.get("id") or ""),
                    "doc_name": str(doc.get("name") or ""),
                    "summary": str(doc.get("summary") or ""),
                })
        if summary_docs:
            _upsert_doc_summaries(dataset_id, summary_docs)
    if success > 0:
        return {"code": 0, "message": f"Submitted {success} docs, {failed} failed."}
    return {"code": -1, "message": "All failed."}


def _extract_docs_list(docs_res):
    data = docs_res.get("data")
    if isinstance(data, dict):
        docs = data.get("docs", [])
        if isinstance(docs, list):
            return docs
    if isinstance(data, list):
        return data
    return []


def _extract_doc_ids(docs):
    ids = []
    for item in docs:
        if isinstance(item, dict) and item.get("id"):
            ids.append(item.get("id"))
    return ids


def delete_dataset_documents(dataset_id):
    docs_res = get_dataset_documents(dataset_id, page=1, page_size=10000)
    docs = _extract_docs_list(docs_res)
    if not docs:
        return {"code": 0, "message": "知识库中无文档"}
    for d in docs:
        path = d.get("path")
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass
    _remove_local_vectors_by_doc_ids(dataset_id, {str(item.get("id") or "") for item in docs if item.get("id")})
    _write_docs(dataset_id, [])
    return {"code": 0, "message": f"已删除 {len(docs)} 个文档"}


def set_dataset_documents_status(dataset_id, doc_ids, enabled=True):
    datasets = _load_datasets()
    if not any(d.get("id") == dataset_id for d in datasets):
        return {"code": -1, "message": "知识库不存在"}
    target_ids = {str(item) for item in (doc_ids or []) if item}
    if not target_ids:
        return {"code": -1, "message": "请选择文档"}
    docs = _read_docs(dataset_id)
    changed = False
    updated = 0
    for doc in docs:
        if str(doc.get("id")) not in target_ids:
            continue
        doc["status"] = "1" if enabled else "0"
        if not enabled and str(doc.get("run") or "").upper() in {"RUNNING", "PROCESSING"}:
            doc["run"] = "PENDING"
            doc["progress"] = 0
            doc["parse_percent"] = 0
        updated += 1
        changed = True
    if not changed:
        return {"code": -1, "message": "未找到可更新的文档"}
    _write_docs(dataset_id, docs)
    action_text = "启用" if enabled else "禁用"
    return {"code": 0, "message": f"已{action_text} {updated} 个文档"}


def enable_dataset_document(dataset_id, doc_ids):
    return set_dataset_documents_status(dataset_id, doc_ids, enabled=True)


def disable_dataset_document(dataset_id, doc_ids):
    return set_dataset_documents_status(dataset_id, doc_ids, enabled=False)


def delete_dataset_documents_by_ids(dataset_id, doc_ids):
    datasets = _load_datasets()
    if not any(d.get("id") == dataset_id for d in datasets):
        return {"code": -1, "message": "知识库不存在"}
    target_ids = {str(item) for item in (doc_ids or []) if item}
    if not target_ids:
        return {"code": -1, "message": "请选择文档"}
    docs = _read_docs(dataset_id)
    keep_docs = []
    delete_docs = []
    for doc in docs:
        if str(doc.get("id")) in target_ids:
            delete_docs.append(doc)
        else:
            keep_docs.append(doc)
    if not delete_docs:
        return {"code": -1, "message": "未找到可删除的文档"}
    for item in delete_docs:
        path = item.get("path")
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass
    _remove_local_vectors_by_doc_ids(dataset_id, {str(item.get("id") or "") for item in delete_docs if item.get("id")})
    _remove_doc_summaries_by_doc_ids(dataset_id, {str(item.get("id") or "") for item in delete_docs if item.get("id")})
    _write_docs(dataset_id, keep_docs)
    return {"code": 0, "message": f"已删除 {len(delete_docs)} 个文档"}


def delete_dataset(dataset_id, force=False):
    datasets = _load_datasets()
    datasets = [d for d in datasets if d.get("id") != dataset_id]
    _save_datasets(datasets)
    ds_dir = _dataset_dir(dataset_id)
    if os.path.exists(ds_dir):
        try:
            shutil.rmtree(ds_dir)
        except Exception:
            if force:
                return {"code": -1, "message": "删除目录失败"}
    if dataset_id in _MINIRAG_CACHE:
        _MINIRAG_CACHE.pop(dataset_id, None)
    return {"code": 0, "message": "删除成功"}


def update_dataset(dataset_id, data):
    datasets = _load_datasets()
    changed = False
    for d in datasets:
        if d.get("id") == dataset_id:
            if "name" in data:
                d["name"] = (data.get("name") or "").strip() or d.get("name")
            changed = True
            break
    if not changed:
        return {"code": -1, "message": "知识库不存在"}
    _save_datasets(datasets)
    return {"code": 0, "data": {"id": dataset_id}}


def _default_prompt():
    return {
        "prompt": "你是一个严谨的知识问答助手。请基于参考资料回答问题。",
        "variables": [{"key": "knowledge", "optional": False}],
        "empty_response": None,
        "similarity_threshold": 0.2,
        "top_n": 8,
    }


def create_local_chat(name):
    chat_id = _new_id()
    now_ms = _now_ms()
    prompt = _default_prompt()
    conn = _get_db_conn()
    try:
        conn.execute(
            "INSERT INTO chats(id, name, description, dataset_ids, create_time_ms, prompt_json) "
            "VALUES(%s, %s, %s, %s, %s, %s)",
            (
                chat_id,
                (name or "").strip() or "新对话",
                "",
                "[]",
                now_ms,
                json.dumps(prompt, ensure_ascii=False),
            ),
        )
        conn.commit()
    except Exception as err:
        raise Exception(f"创建对话失败: {err}")
    finally:
        conn.close()
    chat = {
        "id": chat_id,
        "name": (name or "").strip() or "新对话",
        "description": "",
        "dataset_ids": [],
        "create_time": now_ms,
        "prompt": prompt,
    }
    return {"code": 0, "data": chat}


def get_local_chats(page=1, page_size=100):
    all_chats = _load_chats()
    start = (max(page, 1) - 1) * page_size
    end = start + page_size
    return {"code": 0, "data": all_chats[start:end], "total": len(all_chats)}


def get_local_chat(chat_id):
    conn = _get_db_conn()
    try:
        row = conn.execute(
            "SELECT id, name, description, dataset_ids, create_time_ms, prompt_json "
            "FROM chats WHERE id = %s", (chat_id,)
        ).fetchone()
        if row:
            return {"code": 0, "data": _chat_row_to_dict(row)}
    except Exception:
        pass
    finally:
        conn.close()
    return {"code": 404, "message": "Chat not found"}


def update_local_chat(chat_id, data):
    # Fetch current state
    current_res = get_local_chat(chat_id)
    if current_res.get("code") != 0:
        return {"code": -1, "message": "Chat not found"}
    current = current_res["data"]

    if "name" in data:
        current["name"] = (data.get("name") or "").strip() or current["name"]
    if "description" in data:
        current["description"] = data.get("description") or ""
    if "dataset_ids" in data and isinstance(data.get("dataset_ids"), list):
        current["dataset_ids"] = data.get("dataset_ids")
    if "prompt" in data and isinstance(data.get("prompt"), dict):
        base_prompt = current.get("prompt") if isinstance(current.get("prompt"), dict) else _default_prompt()
        merged = dict(base_prompt)
        merged.update(data.get("prompt"))
        current["prompt"] = merged

    conn = _get_db_conn()
    try:
        conn.execute(
            "UPDATE chats SET name=%s, description=%s, dataset_ids=%s, prompt_json=%s WHERE id=%s",
            (
                current["name"],
                current["description"],
                json.dumps(current.get("dataset_ids") or [], ensure_ascii=False),
                json.dumps(current.get("prompt") or {}, ensure_ascii=False),
                chat_id,
            ),
        )
        conn.commit()
    except Exception as err:
        raise Exception(f"更新对话失败: {err}")
    finally:
        conn.close()
    return {"code": 0, "data": current}


def delete_local_chat(chat_id):
    conn = _get_db_conn()
    try:
        conn.execute("DELETE FROM chats WHERE id = %s", (chat_id,))
        conn.execute("DELETE FROM chat_sessions WHERE chat_id = %s", (chat_id,))
        conn.commit()
    except Exception as err:
        raise Exception(f"删除对话失败: {err}")
    finally:
        conn.close()
    return {"code": 0, "data": {"id": chat_id}}


def create_local_session(chat_id, name="New Session"):
    session_id = _new_id()
    now_ms = _now_ms()
    conn = _get_db_conn()
    try:
        conn.execute(
            "INSERT INTO chat_sessions(chat_id, session_id, updated_at_ms) "
            "VALUES(%s, %s, %s) ON CONFLICT(chat_id) DO UPDATE SET "
            "session_id=excluded.session_id, updated_at_ms=excluded.updated_at_ms",
            (chat_id, session_id, now_ms),
        )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()
    return {"code": 0, "data": {"id": session_id, "name": name or "New Session", "create_time": now_ms}}


def _find_chat(chat_id: str) -> Optional[dict]:
    conn = _get_db_conn()
    try:
        row = conn.execute(
            "SELECT id, name, description, dataset_ids, create_time_ms, prompt_json "
            "FROM chats WHERE id = %s", (chat_id,)
        ).fetchone()
        if row:
            return _chat_row_to_dict(row)
    except Exception:
        pass
    finally:
        conn.close()
    return None


def _is_doc_ready_for_rag(doc: dict) -> bool:
    run_state = str(doc.get("run") or doc.get("run_status") or "").strip().upper()
    chunk_count = int(doc.get("chunk_count") or 0)
    chunk_total = int(doc.get("chunk_total") or chunk_count or 0)
    chunk_done = int(doc.get("chunk_done") or (chunk_total if run_state == "DONE" else 0) or 0)
    parse_percent = int(doc.get("parse_percent") or doc.get("progress") or 0)
    vector_status = str(doc.get("vector_status") or "").strip().upper()
    vector_ready = vector_status in {"INDEXED", "DONE"}
    return (
        str(doc.get("status", "")).strip() == "1"
        and run_state == "DONE"
        and chunk_total > 0
        and chunk_done >= chunk_total
        and chunk_count > 0
        and parse_percent >= 100
        and vector_ready
    )


def _resolve_chat_dataset_ids(chat: dict) -> List[str]:
    configured = [str(x) for x in (chat.get("dataset_ids") or []) if str(x).strip()]
    if configured:
        return configured
    resolved = []
    for ds in _load_datasets():
        if str(ds.get("status", "")).strip() != "1":
            continue
        ds_id = str(ds.get("id") or "").strip()
        if not ds_id:
            continue
        docs = _read_docs(ds_id)
        if any(_is_doc_ready_for_rag(doc) for doc in docs):
            resolved.append(ds_id)
    return resolved


# ── query keyword extraction (lightweight, no LLM cost) ─────────────────

_QUERY_STOPWORDS: set = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been",
    "being", "have", "has", "had", "do", "does", "did", "will",
    "would", "could", "should", "may", "might", "can", "shall",
    "to", "of", "in", "for", "on", "with", "at", "by", "from",
    "and", "or", "not", "this", "that", "it", "its", "what",
    "which", "who", "whom", "how", "when", "where", "why",
    "i", "me", "my", "we", "our", "you", "your", "he", "she",
    "him", "her", "they", "them", "their", "but", "if", "so",
    "no", "as", "all", "just", "about", "into", "over", "than",
    "then", "also", "very", "only", "some", "any", "each",
    "most", "other", "more", "such", "these", "those", "one",
    "two", "new", "like", "up", "out", "now",
}


def _extract_query_keywords_lightweight(question: str) -> list[str]:
    """Extract keywords from a query without an LLM call.

    Uses regex tokenization + stopword filtering.  Returns deduplicated
    list of significant tokens (max 20).
    """
    tokens = re.findall(r"[a-zA-Z]{2,}", question.lower())
    keywords = [t for t in tokens if t not in _QUERY_STOPWORDS]
    # Deduplicate while preserving order
    seen: set = set()
    result: list[str] = []
    for kw in keywords:
        if kw not in seen:
            seen.add(kw)
            result.append(kw)
    return result[:20]


def _collect_context(question: str, dataset_ids: List[str], top_n: int = 5, force_strict: bool = False) -> List[dict]:
    retrieval_mode = _retrieval_mode()
    if force_strict:
        retrieval_mode = "strict"
    similarity_threshold = _rag_similarity_threshold()
    rag_scored = []
    fallback_items = []
    for ds_id in dataset_ids or []:
        rag = _get_minirag(ds_id)
        docs = _read_docs(ds_id)
        enabled_docs = [doc for doc in docs if str(doc.get("status")) == "1" and _is_doc_ready_for_rag(doc)]
        # ── Build / reuse chunk-to-doc mapping ────────────────────────
        # Compute a lightweight fingerprint of enabled docs to avoid
        # rebuilding the map and hybrid index on every query.
        doc_fingerprint = hashlib.md5(
            json.dumps(
                sorted(
                    (str(d.get("id") or ""), int(d.get("chunk_count") or 0))
                    for d in enabled_docs
                ),
                sort_keys=True,
            ).encode()
        ).hexdigest()
        cached_entry = _CHUNK_MAP_CACHE.get(ds_id)
        chunk_to_doc = cached_entry[1] if (cached_entry and cached_entry[0] == doc_fingerprint) else None

        if chunk_to_doc is None:
            chunk_to_doc = {}
            doc_text_map = {}
            doc_text_lower_map = {}
            for doc in enabled_docs:
                doc_id = str(doc.get("id") or "")
                if not doc_id:
                    continue
                # Prefer cached text_preview; only read full file for
                # documents that lack pre-computed chunk ids.
                text = doc.get("text_preview", "") or ""
                chunk_ids = _doc_chunk_id_set(doc)
                if not chunk_ids:
                    if not text:
                        text = _extract_text_from_path(doc.get("path", "")) or ""
                    if text:
                        chunk_ids = {_chunk_hash_id(one) for one in _extract_chunk_texts(text, rag)}
                doc_text_map[doc_id] = text
                doc_text_lower_map[doc_id] = text.lower()
                for chunk_id in chunk_ids:
                    chunk_to_doc[chunk_id] = doc
            _CHUNK_MAP_CACHE[ds_id] = (doc_fingerprint, chunk_to_doc, doc_text_map, doc_text_lower_map)
        else:
            doc_text_map = cached_entry[2]
            doc_text_lower_map = cached_entry[3]

        # ── Stage 1: Document-level coarse filtering ──
        candidate_doc_ids: Optional[set] = None
        if _two_stage_retrieval_enabled():
            summary_index = _load_doc_summary_index(ds_id)
            if summary_index.get("summaries"):
                min_score = _two_stage_doc_min_score()
                # Adaptive top_k: never exceed actual summary count
                summary_count = len(summary_index.get("summaries", []))
                configured_count = _two_stage_doc_candidate_count()
                adaptive_top_k = min(configured_count, max(5, summary_count))
                doc_candidates = _query_doc_summaries(
                    ds_id, question,
                    top_k=adaptive_top_k,
                )
                # Filter by minimum score threshold (exclude irrelevant docs)
                candidate_doc_ids = {
                    c["doc_id"] for c in doc_candidates
                    if c.get("doc_id") and float(c.get("distance") or 0) >= min_score
                }
                # Docs without a summary (legacy docs) are never filtered out
                for doc in enabled_docs:
                    doc_id = str(doc.get("id") or "")
                    if not doc.get("summary"):
                        candidate_doc_ids.add(doc_id)
                # Cross-validate: only keep docs that are enabled and ready
                enabled_doc_ids = {
                    str(doc.get("id") or "")
                    for doc in enabled_docs
                    if _is_doc_ready_for_rag(doc)
                }
                candidate_doc_ids = candidate_doc_ids & enabled_doc_ids
                # Only rebuild chunk_to_doc if docs were actually filtered out
                all_enabled_ids = {str(doc.get("id") or "") for doc in enabled_docs}
                if candidate_doc_ids and candidate_doc_ids != all_enabled_ids:
                    enabled_docs = [d for d in enabled_docs
                                    if str(d.get("id") or "") in candidate_doc_ids]
                    chunk_to_doc = {}
                    doc_text_map = {}
                    doc_text_lower_map = {}
                    for doc in enabled_docs:
                        doc_id = str(doc.get("id") or "")
                        if not doc_id:
                            continue
                        text = doc.get("text_preview", "") or ""
                        chunk_ids = _doc_chunk_id_set(doc)
                        if not chunk_ids:
                            if not text:
                                text = _extract_text_from_path(doc.get("path", "")) or ""
                            if text:
                                chunk_ids = {_chunk_hash_id(one) for one in _extract_chunk_texts(text, rag)}
                        doc_text_map[doc_id] = text
                        doc_text_lower_map[doc_id] = text.lower()
                        for chunk_id in chunk_ids:
                            chunk_to_doc[chunk_id] = doc
                    _CHUNK_MAP_CACHE[ds_id] = (doc_fingerprint, chunk_to_doc, doc_text_map, doc_text_lower_map)
                else:
                    # No effective filtering — keep full candidate set, skip rebuild
                    candidate_doc_ids = None
            # else: summary index empty → fall through to flat retrieval

        # ── Stage 2: Retrieval (local sparse PRIMARY, MiniRAG dense optional) ──
        vector_hits = _query_local_vector_chunks(
            ds_id, question, top_k=max(top_n * 5, 12),
            doc_id_filter=candidate_doc_ids,
        )
        # Also try MiniRAG dense (Qdrant) as an additive source
        dense_hits = _query_rag_chunks(rag, question, top_k=max(top_n * 5, 12))
        if dense_hits:
            seen_ids = {h.get("id") for h in vector_hits}
            for dh in dense_hits:
                if dh.get("id") not in seen_ids:
                    vector_hits.append(dh)
                    seen_ids.add(dh.get("id"))

        # ── Hybrid BM25 re-rank (when chunk texts are available) ──
        hybrid_mode = False
        hybrid_ret = _get_hybrid_retriever(ds_id)
        if hybrid_ret is not None and vector_hits:
            # Lazily index chunk texts for BM25
            if hybrid_ret.chunk_count != len(chunk_to_doc):
                try:
                    chunk_texts_all: dict = {}
                    # Try MiniRAG KV store first
                    text_db = getattr(rag, "text_chunks", None) if rag else None
                    if text_db is not None:
                        all_keys = _run_async(text_db.get_all_keys()) or []
                        if all_keys:
                            recs = _run_async(text_db.get_by_ids(all_keys[:50000])) or []
                            for k, r in zip(all_keys, recs):
                                if isinstance(r, dict):
                                    txt = (r.get("content") or "").strip()
                                    if txt:
                                        chunk_texts_all[k] = txt
                    # Fallback: extract chunk texts from documents (for datasets
                    # where MiniRAG cache was never fully built)
                    if not chunk_texts_all:
                        for cid in list(chunk_to_doc.keys())[:50000]:
                            doc = chunk_to_doc.get(cid)
                            if doc:
                                text = (doc.get("text_preview") or
                                        _extract_text_from_path(doc.get("path", "")) or "")
                                if text:
                                    chunk_texts_all[cid] = text[:1200]
                    if chunk_texts_all:
                        hybrid_ret.index_chunks(chunk_texts_all)
                except Exception:
                    pass

            if hybrid_ret.chunk_count > 0:
                try:
                    # Extract query keywords for keyword-index matching
                    query_kw = _extract_query_keywords_lightweight(question)

                    fused_hits = hybrid_ret.search(
                        question, vector_hits,
                        top_k=min(len(vector_hits), max(top_n * 5, 12)),
                        query_keywords=query_kw,
                    )
                    if fused_hits:
                        id_to_dense = {h.get("id"): h for h in vector_hits}
                        vector_hits = []
                        for fh in fused_hits:
                            cid = fh["id"]
                            entry = id_to_dense.get(cid, {})
                            vector_hits.append({
                                "id": cid,
                                "distance": fh["score"],
                                "dense_score": fh.get("dense_score", 0),
                                "sparse_score": fh.get("sparse_score", 0),
                                "text": entry.get("text", ""),
                                "doc_id": entry.get("doc_id", ""),
                            })
                        hybrid_mode = True
                except Exception:
                    pass  # fall through to sparse-only

        if vector_hits:
            chunk_ids = [str(item.get("id") or "").strip() for item in vector_hits if str(item.get("id") or "").strip()]
            chunk_records = _load_chunk_records(rag, chunk_ids) if rag else []
            chunk_record_map = {}
            for chunk_id, chunk_record in zip(chunk_ids, chunk_records):
                chunk_record_map[chunk_id] = chunk_record
            merged_by_doc = {}
            for hit in vector_hits:
                chunk_id = str(hit.get("id") or "").strip()
                if not chunk_id:
                    continue
                doc = chunk_to_doc.get(chunk_id)
                chunk_text = ""
                chunk_record = chunk_record_map.get(chunk_id)
                if isinstance(chunk_record, dict):
                    chunk_text = (chunk_record.get("content") or "").strip()
                if not chunk_text:
                    chunk_text = (hit.get("text") or "").strip()
                if not doc and chunk_text:
                    doc = _match_doc_by_chunk_content(chunk_text, enabled_docs, doc_text_lower_map)
                if not doc:
                    hit_doc_id = str(hit.get("doc_id") or "").strip()
                    if hit_doc_id:
                        doc = next((one for one in enabled_docs if str(one.get("id") or "") == hit_doc_id), None)
                if not doc:
                    continue
                doc_id = str(doc.get("id") or "")
                if not doc_id:
                    continue
                score = float(hit.get("distance") or 0.0)
                if score < similarity_threshold:
                    continue
                existing = merged_by_doc.get(doc_id)
                if not existing or score > float(existing.get("score") or 0.0):
                    merged_by_doc[doc_id] = {
                        "dataset_id": ds_id,
                        "doc_id": doc_id,
                        "doc_name": doc.get("name"),
                        "score": score,
                        "text": (chunk_text or doc_text_map.get(doc_id, ""))[:4000],
                        "chunk_count": int(doc.get("chunk_count") or 0),
                    }
            rag_scored.extend(merged_by_doc.values())
        for doc in docs:
            if doc.get("status") != "1":
                continue
            text = _extract_text_from_path(doc.get("path", "")) or doc.get("text_preview", "")
            if not text:
                continue
            item = {
                "dataset_id": ds_id,
                "doc_id": doc.get("id"),
                "doc_name": doc.get("name"),
                "score": 0,
                "text": text[:4000],
                "chunk_count": int(doc.get("chunk_count") or 0),
            }
            fallback_items.append(item)
    rag_scored.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)

    # ── Cross-Encoder Rerank ──────────────────────────────────────────
    if rag_scored:
        reranker = _get_reranker()
        if reranker is not None:
            # Take more candidates than needed for reranking
            candidate_n = min(len(rag_scored), max(top_n * 3, 10))
            candidates = rag_scored[:candidate_n]
            try:
                reranked = reranker.rerank_hits(
                    query=question,
                    hits=candidates,
                    text_key="text",
                    top_n=top_n,
                )
                if reranked:
                    rag_scored = reranked
            except Exception:
                pass  # fall through to un-reranked results
    # ──────────────────────────────────────────────────────────────────

    if rag_scored:
        return [{k: v for k, v in item.items() if k != "chunk_count"} for item in rag_scored[:top_n]]
    if retrieval_mode == "strict":
        return []
    fallback_items.sort(key=lambda x: x["chunk_count"], reverse=True)
    return [{k: v for k, v in item.items() if k != "chunk_count"} for item in fallback_items[:top_n]]


def _collect_context_via_minirag(
    question: str,
    dataset_ids: List[str],
    top_n: int = 5,
    mode: str = "light",
) -> List[dict]:
    """Collect context using MiniRAG's graph-aware query modes (light/mini).

    Unlike ``_collect_context`` (naive vector-only), this calls
    ``rag.query(question, QueryParam(mode=mode, only_need_context=True))``
    to leverage entity extraction, knowledge-graph traversal, and
    reasoning-path scoring from MiniRAG's core engine.

    Returns the same ``List[dict]`` shape as ``_collect_context`` so that
    ``_llm_answer`` and ``_llm_answer_stream`` work unchanged.

    Falls back to ``_collect_context`` if graph retrieval produces nothing.
    """
    if mode not in ("light", "mini"):
        return _collect_context(question, dataset_ids, top_n=top_n, force_strict=True)

    _, QueryParam, _, _, _ = _load_minirag_modules()
    if not QueryParam:
        return _collect_context(question, dataset_ids, top_n=top_n, force_strict=True)

    for ds_id in (dataset_ids or []):
        rag = _get_minirag(ds_id)
        if not rag:
            continue

        # Check that the knowledge graph has entities (required for light/mini)
        graph = getattr(rag, "chunk_entity_relation_graph", None)
        if graph is None:
            continue

        try:
            nx_graph = getattr(graph, "_graph", None)
            if nx_graph is not None and hasattr(nx_graph, "number_of_nodes"):
                if nx_graph.number_of_nodes() == 0:
                    continue
        except Exception:
            pass

        try:
            param = QueryParam(
                mode=mode,
                only_need_context=True,
                top_k=max(top_n * 3, 30),
                max_token_for_text_unit=4000,
            )
            context_text = rag.query(question, param)

            if not context_text or context_text == (
                "I'm sorry, I couldn't find any relevant information in the knowledge graph to answer your "
                "question. Please check whether the document is correctly loaded and the entity and "
                "relationship extraction have been completed."
            ):
                continue

            _CHAT_TRACE_LOGGER.info(
                "collect_context_via_minirag: mode=%s ds=%s context_len=%d",
                mode, ds_id, len(context_text),
            )

            # Wrap as a single rich context item.  _llm_answer joins all
            # items into one string, so preserving the graph's structured
            # output is preferable to splitting it artificially.
            return [{
                "dataset_id": ds_id,
                "doc_id": "_graph_context_",
                "doc_name": f"Knowledge Graph ({mode} mode)",
                "score": 0.92,
                "text": context_text,
            }]
        except Exception:
            _CHAT_TRACE_LOGGER.warning(
                "collect_context_via_minirag failed for mode=%s ds=%s",
                mode, ds_id, exc_info=True,
            )
            continue

    # Graph retrieval failed or empty — fall back to naive vector search
    _CHAT_TRACE_LOGGER.info(
        "collect_context_via_minirag: falling back to naive vector search (mode=%s)", mode
    )
    return _collect_context(question, dataset_ids, top_n=top_n, force_strict=True)


def _multi_agent_completion(
    chat_id: str,
    question: str,
    dataset_ids: List[str],
    history_messages: Optional[List[dict]] = None,
    rag_mode: str = "naive",
    top_n: int = 5,
    request_id: Optional[str] = None,
) -> Optional[dict]:
    """Run Phase 4 multi-agent collaboration and return ``{answer, references, ...}``.

    Returns ``None`` if the multi-agent module fails to load or the query is
    too simple — caller should fall back to Phase 2 single agent.
    """
    try:
        from .multi_agent import multi_agent_completion as _multi_impl
    except ImportError:
        _CHAT_TRACE_LOGGER.warning("multi_agent module not available, falling back to Phase 2")
        return None

    try:
        return _multi_impl(
            chat_id=chat_id,
            question=question,
            dataset_ids=dataset_ids,
            history_messages=history_messages,
            rag_mode=rag_mode,
            top_n=top_n,
            request_id=request_id,
        )
    except Exception as exc:
        _CHAT_TRACE_LOGGER.error("Multi-agent collaboration failed: %s", exc, exc_info=True)
        return None  # signal caller to fall back to Phase 2


def _multi_agent_completion_stream(
    chat_id: str,
    question: str,
    dataset_ids: List[str],
    history_messages: Optional[List[dict]] = None,
    rag_mode: str = "naive",
    top_n: int = 5,
    request_id: Optional[str] = None,
):
    """Streaming version of :func:`_multi_agent_completion`.

    Yields SSE-compatible dicts. Falls back to empty generator on failure.
    """
    try:
        from .multi_agent import multi_agent_completion_stream as _multi_stream_impl
    except ImportError:
        _CHAT_TRACE_LOGGER.warning("multi_agent module not available, falling back to Phase 2")
        yield from []
        return

    try:
        yield from _multi_stream_impl(
            chat_id=chat_id,
            question=question,
            dataset_ids=dataset_ids,
            history_messages=history_messages,
            rag_mode=rag_mode,
            top_n=top_n,
            request_id=request_id,
        )
    except Exception as exc:
        _CHAT_TRACE_LOGGER.error("Multi-agent streaming failed: %s", exc, exc_info=True)
        yield from []


def _agent_chat_completion(
    chat_id: str,
    question: str,
    dataset_ids: List[str],
    history_messages: Optional[List[dict]] = None,
    rag_mode: str = "naive",
    top_n: int = 5,
    request_id: Optional[str] = None,
) -> dict:
    """Run the LangGraph ReAct agent and return ``{answer, references, tool_calls, ...}``.

    Falls back to the Phase 1 static pipeline if the agent module fails to load.
    """
    try:
        from .rag_agent import agent_chat_completion as _agent_impl
    except ImportError:
        _CHAT_TRACE_LOGGER.warning("rag_agent module not available, falling back to Phase 1 pipeline")
        return None  # signal caller to fall back

    try:
        return _agent_impl(
            chat_id=chat_id,
            question=question,
            dataset_ids=dataset_ids,
            history_messages=history_messages,
            rag_mode=rag_mode,
            top_n=top_n,
            request_id=request_id,
        )
    except Exception as exc:
        _CHAT_TRACE_LOGGER.error("ReAct agent failed: %s", exc, exc_info=True)
        return None  # signal caller to fall back


def _agent_chat_completion_stream(
    chat_id: str,
    question: str,
    dataset_ids: List[str],
    history_messages: Optional[List[dict]] = None,
    rag_mode: str = "naive",
    top_n: int = 5,
    request_id: Optional[str] = None,
):
    """Streaming version of :func:`_agent_chat_completion`.  Yields SSE-compatible dicts.

    Falls back to the Phase 1 streaming pipeline if the agent module fails to load.
    """
    try:
        from .rag_agent import agent_chat_completion_stream as _agent_stream_impl
    except ImportError:
        _CHAT_TRACE_LOGGER.warning("rag_agent module not available, falling back to Phase 1 pipeline")
        yield from []
        return

    try:
        yield from _agent_stream_impl(
            chat_id=chat_id,
            question=question,
            dataset_ids=dataset_ids,
            history_messages=history_messages,
            rag_mode=rag_mode,
            top_n=top_n,
            request_id=request_id,
        )
    except Exception as exc:
        _CHAT_TRACE_LOGGER.error("ReAct agent streaming failed: %s", exc, exc_info=True)
        yield from []


def _mini_query(dataset_ids: List[str], question: str) -> str:
    _, QueryParam, _, _, _ = _load_minirag_modules()
    if not QueryParam:
        return ""
    for ds_id in dataset_ids or []:
        rag = _get_minirag(ds_id)
        if not rag:
            continue
        try:
            answer = rag.query(question, param=QueryParam(mode="mini"))
            if answer:
                return str(answer)
        except Exception:
            continue
    return ""


def _llm_answer(question: str, context_items: List[dict], chat: dict, history_messages: list = None) -> str:
    context_text = "\n\n".join(
        [f"[{i+1}] {x.get('doc_name')}\n{x.get('text')}" for i, x in enumerate(context_items)]
    )
    if not context_items:
        base_prompt = (
            "你是一个严谨的学术知识问答助手。\n"
            "【重要】当前没有检索到任何相关的参考资料，这意味着知识库中可能不包含回答该问题所需的文献。\n"
            "你必须遵守以下规则：\n"
            "1. 绝对禁止使用你的训练数据或自身知识来回答用户的问题；\n"
            "2. 你必须明确告知用户：「抱歉，在当前知识库中未检索到与该问题相关的文献资料，无法给出有依据的回答。建议您尝试更换关键词、缩小问题范围，或向知识库中添加相关论文后再提问。」；\n"
            "3. 不要提供任何建议、思路、方法或解释——即使你知道答案；\n"
            "4. 不要猜测用户可能需要的其他关键词。"
        )
    else:
        base_prompt = (
            "你是一个严谨的学术知识问答助手，你的回答必须严格遵循以下规则：\n"
            "1. 只能使用「参考资料」中明确提供的信息来回答问题，禁止使用你的训练数据或世界知识；\n"
            "2. 回答中的每一个事实性陈述，都必须能在参考资料中找到直接依据；\n"
            "3. 如果参考资料不包含回答问题所需的全部信息，必须明确说明「根据现有资料，无法完整回答」；\n"
            "4. 不要推测、延伸或补充参考资料中没有的内容；\n"
            "5. 不要编造任何数据、人名、结论或引用，不要在正文里生成 [1][2] 等伪引用编号；\n"
            "6. 如果参考资料之间存在矛盾，请如实指出。"
        )
    prompt_cfg = chat.get("prompt")
    if isinstance(prompt_cfg, dict):
        base_prompt = prompt_cfg.get("prompt") or base_prompt
    chat_provider = _resolve_provider_for("chat")
    api_key, base_url = _resolve_provider_credentials(chat_provider)
    model = os.getenv("LOCAL_RAG_CHAT_MODEL") or os.getenv("DASHSCOPE_MODEL") or "THUDM/GLM-4-9B-0414"
    if not api_key:
        if context_items:
            return "基于本地知识库检索结果：\n" + "\n\n".join(
                [f"- {x.get('doc_name')}: {x.get('text')[:300]}" for x in context_items[:3]]
            )
        return "当前未配置可用的大模型API，且未检索到足够的本地知识片段。"
    try:
        timeout_sec = _chat_timeout_rag_seconds()
        client = _get_openai_client(chat_provider, model, api_key, base_url, timeout_sec)
        if not context_items:
            user_prompt = f"问题：{question}"
        else:
            user_prompt = f"问题：{question}\n\n参考资料：\n{context_text}"
        # 构建包含对话历史的消息列表，实现多轮记忆（token 感知截断 + 早期消息总结摘要）
        max_context = _get_max_context_tokens()
        max_output = _get_max_output_tokens()
        llm_messages = [{"role": "system", "content": base_prompt}]
        base_tokens = _estimate_tokens(base_prompt) + _estimate_tokens(user_prompt) + max_output + 500  # 500 安全余量
        history_budget = max(0, max_context - base_tokens)
        history_list = history_messages or []
        truncated_history, summary = _build_history_with_summary(
            history_list, history_budget, client, model
        )
        # 如果有早期对话摘要，作为系统信息注入
        if summary:
            summary_msg = (
                f"【此前对话摘要】以下是用户与助手之间早期对话的摘要，"
                f"请结合这些背景信息理解当前问题：\n{summary}"
            )
            llm_messages.append({"role": "system", "content": summary_msg})
        for msg in truncated_history:
            role = str(msg.get("role") or "user")
            content = str(msg.get("content") or "")
            if role in ("user", "assistant") and content:
                llm_messages.append({"role": role, "content": content})
        llm_messages.append({"role": "user", "content": user_prompt})
        completion = client.chat.completions.create(
            model=model,
            messages=llm_messages,
            max_tokens=max_output,
            temperature=0.3,
            frequency_penalty=0.3,
            presence_penalty=0.2,
            timeout=timeout_sec,
        )
        return (completion.choices[0].message.content or "").strip()
    except Exception as e:
        if context_items:
            return f"模型调用失败({e})，以下为本地检索片段：\n" + "\n\n".join(
                [f"- {x.get('doc_name')}: {x.get('text')[:300]}" for x in context_items[:3]]
            )
        return f"模型调用失败：{e}"


def _should_bypass_rag(question: str) -> bool:
    result = _classify_chat_intent(question)
    return result.get("intent") == "smalltalk"


def _general_chat_answer(question: str, history_messages: list = None) -> str:
    q = (question or "").strip()
    if not q:
        return "你好，我在。"
    chat_provider = _resolve_provider_for("chat")
    api_key, base_url = _resolve_provider_credentials(chat_provider)
    model = os.getenv("LOCAL_RAG_CHAT_MODEL") or os.getenv("DASHSCOPE_MODEL") or "THUDM/GLM-4-9B-0414"
    if not api_key:
        if any(k in q for k in ["你好", "您好", "hi", "hello", "hey", "在吗"]):
            return "你好，我在。你可以直接说需求，我会尽量简洁地帮你处理。"
        return "收到，你继续说，我在听。"
    try:
        timeout_sec = _chat_timeout_smalltalk_seconds()
        client = _get_openai_client(chat_provider, model, api_key, base_url, timeout_sec)
        # 构建包含对话历史的消息列表，实现多轮记忆（token 感知截断 + 早期消息总结摘要）
        max_context = _get_max_context_tokens()
        max_output = _get_max_output_tokens()
        system_prompt = (
            "你是简洁友好的中文助手。闲聊场景直接回答，不要引用资料，不要提到知识库。\n"
            "重要规则：如果用户输入过于简短或模糊（如单个数字、字母、符号），无法确定意图时，"
            "请礼貌地要求用户澄清，不要猜测或延续之前的对话主题。"
        )
        llm_messages = [{"role": "system", "content": system_prompt}]
        base_tokens = _estimate_tokens(system_prompt) + _estimate_tokens(q) + max_output + 500  # 500 安全余量
        history_budget = max(0, max_context - base_tokens)
        history_list = history_messages or []
        truncated_history, summary = _build_history_with_summary(
            history_list, history_budget, client, model
        )
        # 如果有早期对话摘要，作为系统信息注入
        if summary:
            summary_msg = (
                f"【此前对话摘要】以下是用户与助手之间早期对话的摘要，"
                f"请结合这些背景信息理解当前问题：\n{summary}"
            )
            llm_messages.append({"role": "system", "content": summary_msg})
        for msg in truncated_history:
            role = str(msg.get("role") or "user")
            content = str(msg.get("content") or "")
            if role in ("user", "assistant") and content:
                llm_messages.append({"role": role, "content": content})
        llm_messages.append({"role": "user", "content": q})
        completion = client.chat.completions.create(
            model=model,
            messages=llm_messages,
            max_tokens=max_output,
            temperature=0.4,
            timeout=timeout_sec,
        )
        answer = (completion.choices[0].message.content or "").strip()
        return answer or "你好，我在。"
    except Exception:
        return "你好，我在。你可以继续提问。"


# ── Streaming LLM generators ──────────────────────────────────────────────

def _llm_answer_stream(question: str, context_items: List[dict], chat: dict, history_messages: list = None):
    """Streaming version of :func:`_llm_answer`.  Yields ``(token, done, answer, error)`` tuples.

    Each yield is a dict:
        ``{"token": str, "done": False}`` — partial token
        ``{"done": True, "answer": str, "references": list}`` — final
        ``{"done": True, "error": str}`` — error
    """
    context_text = "\n\n".join(
        [f"[{i+1}] {x.get('doc_name')}\n{x.get('text')}" for i, x in enumerate(context_items)]
    )
    if not context_items:
        base_prompt = (
            "你是一个严谨的学术知识问答助手。\n"
            "【重要】当前没有检索到任何相关的参考资料，这意味着知识库中可能不包含回答该问题所需的文献。\n"
            "你必须遵守以下规则：\n"
            "1. 绝对禁止使用你的训练数据或自身知识来回答用户的问题；\n"
            "2. 你必须明确告知用户：「抱歉，在当前知识库中未检索到与该问题相关的文献资料，无法给出有依据的回答。建议您尝试更换关键词、缩小问题范围，或向知识库中添加相关论文后再提问。」；\n"
            "3. 不要提供任何建议、思路、方法或解释——即使你知道答案；\n"
            "4. 不要猜测用户可能需要的其他关键词。"
        )
    else:
        base_prompt = (
            "你是一个严谨的学术知识问答助手，你的回答必须严格遵循以下规则：\n"
            "1. 只能使用「参考资料」中明确提供的信息来回答问题，禁止使用你的训练数据或世界知识；\n"
            "2. 回答中的每一个事实性陈述，都必须能在参考资料中找到直接依据；\n"
            "3. 如果参考资料不包含回答问题所需的全部信息，必须明确说明「根据现有资料，无法完整回答」；\n"
            "4. 不要推测、延伸或补充参考资料中没有的内容；\n"
            "5. 不要编造任何数据、人名、结论或引用，不要在正文里生成 [1][2] 等伪引用编号；\n"
            "6. 如果参考资料之间存在矛盾，请如实指出。"
        )
    prompt_cfg = chat.get("prompt")
    if isinstance(prompt_cfg, dict):
        base_prompt = prompt_cfg.get("prompt") or base_prompt
    chat_provider = _resolve_provider_for("chat")
    api_key, base_url = _resolve_provider_credentials(chat_provider)
    model = os.getenv("LOCAL_RAG_CHAT_MODEL") or os.getenv("DASHSCOPE_MODEL") or "THUDM/GLM-4-9B-0414"

    references = [
        {"dataset_id": x.get("dataset_id"), "document_id": x.get("doc_id"),
         "document_name": x.get("doc_name"), "score": x.get("score")}
        for x in context_items
    ]

    if not api_key:
        if context_items:
            fallback = "基于本地知识库检索结果：\n" + "\n\n".join(
                [f"- {x.get('doc_name')}: {x.get('text')[:300]}" for x in context_items[:3]]
            )
        else:
            fallback = "当前未配置可用的大模型API，且未检索到足够的本地知识片段。"
        yield {"done": True, "answer": fallback, "references": references}
        return

    try:
        timeout_sec = _chat_timeout_rag_seconds()
        client = _get_openai_client(chat_provider, model, api_key, base_url, timeout_sec)
        if not context_items:
            user_prompt = f"问题：{question}"
        else:
            user_prompt = f"问题：{question}\n\n参考资料：\n{context_text}"
        max_context = _get_max_context_tokens()
        max_output = _get_max_output_tokens()
        llm_messages = [{"role": "system", "content": base_prompt}]
        base_tokens = _estimate_tokens(base_prompt) + _estimate_tokens(user_prompt) + max_output + 500
        history_budget = max(0, max_context - base_tokens)
        history_list = history_messages or []
        truncated_history, summary = _build_history_with_summary(
            history_list, history_budget, client, model
        )
        if summary:
            summary_msg = (
                f"【此前对话摘要】以下是用户与助手之间早期对话的摘要，"
                f"请结合这些背景信息理解当前问题：\n{summary}"
            )
            llm_messages.append({"role": "system", "content": summary_msg})
        for msg in truncated_history:
            role = str(msg.get("role") or "user")
            content = str(msg.get("content") or "")
            if role in ("user", "assistant") and content:
                llm_messages.append({"role": role, "content": content})
        llm_messages.append({"role": "user", "content": user_prompt})

        stream = client.chat.completions.create(
            model=model,
            messages=llm_messages,
            max_tokens=max_output,
            temperature=0.3,
            frequency_penalty=0.3,
            presence_penalty=0.2,
            timeout=timeout_sec,
            stream=True,
        )
        full_answer = []
        for chunk in stream:
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and delta.content:
                full_answer.append(delta.content)
                yield {"token": delta.content, "done": False}
        answer = "".join(full_answer).strip()
        yield {"done": True, "answer": answer, "references": references}
    except Exception as e:
        if context_items:
            fallback = f"模型调用失败({e})，以下为本地检索片段：\n" + "\n\n".join(
                [f"- {x.get('doc_name')}: {x.get('text')[:300]}" for x in context_items[:3]]
            )
            yield {"done": True, "answer": fallback, "references": references}
        else:
            yield {"done": True, "error": f"模型调用失败：{e}"}


def _general_chat_answer_stream(question: str, history_messages: list = None):
    """Streaming version of :func:`_general_chat_answer`."""
    q = (question or "").strip()
    if not q:
        yield {"done": True, "answer": "你好，我在。", "references": []}
        return

    chat_provider = _resolve_provider_for("chat")
    api_key, base_url = _resolve_provider_credentials(chat_provider)
    model = os.getenv("LOCAL_RAG_CHAT_MODEL") or os.getenv("DASHSCOPE_MODEL") or "THUDM/GLM-4-9B-0414"

    if not api_key:
        if any(k in q for k in ["你好", "您好", "hi", "hello", "hey", "在吗"]):
            yield {"done": True, "answer": "你好，我在。你可以直接说需求，我会尽量简洁地帮你处理。", "references": []}
        else:
            yield {"done": True, "answer": "收到，你继续说，我在听。", "references": []}
        return

    try:
        timeout_sec = _chat_timeout_smalltalk_seconds()
        client = _get_openai_client(chat_provider, model, api_key, base_url, timeout_sec)
        max_context = _get_max_context_tokens()
        max_output = _get_max_output_tokens()
        system_prompt = "你是简洁友好的中文助手。闲聊场景直接回答，不要引用资料，不要提到知识库。"
        llm_messages = [{"role": "system", "content": system_prompt}]
        base_tokens = _estimate_tokens(system_prompt) + _estimate_tokens(q) + max_output + 500
        history_budget = max(0, max_context - base_tokens)
        history_list = history_messages or []
        truncated_history, summary = _build_history_with_summary(
            history_list, history_budget, client, model
        )
        if summary:
            summary_msg = (
                f"【此前对话摘要】以下是用户与助手之间早期对话的摘要，"
                f"请结合这些背景信息理解当前问题：\n{summary}"
            )
            llm_messages.append({"role": "system", "content": summary_msg})
        for msg in truncated_history:
            role = str(msg.get("role") or "user")
            content = str(msg.get("content") or "")
            if role in ("user", "assistant") and content:
                llm_messages.append({"role": role, "content": content})
        llm_messages.append({"role": "user", "content": q})

        stream = client.chat.completions.create(
            model=model,
            messages=llm_messages,
            max_tokens=max_output,
            temperature=0.4,
            timeout=timeout_sec,
            stream=True,
        )
        full_answer = []
        for chunk in stream:
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and delta.content:
                full_answer.append(delta.content)
                yield {"token": delta.content, "done": False}
        answer = "".join(full_answer).strip()
        yield {"done": True, "answer": answer or "你好，我在。", "references": []}
    except Exception:
        yield {"done": True, "answer": "你好，我在。你可以继续提问。", "references": []}


def chat_completion_local_stream(chat_id, messages, session_id=None, request_id=None):
    """Streaming entry point for chat completions.

    This is a generator.  Yields SSE-ready dicts:
        ``{"token": str}`` — partial content token
        ``{"done": True, "answer": str, "references": list}`` — completion signal
        ``{"error": str}`` — error (terminal)

    The caller is responsible for saving the final answer to chat history.
    """
    if not messages:
        yield {"error": "No messages provided"}
        return

    chat = _find_chat(chat_id)
    if not chat:
        yield {"error": "Chat not found"}
        return

    question = (messages[-1] or {}).get("content", "")
    history_messages = messages[:-1] if len(messages) > 1 else []
    top_n = 5
    if isinstance(chat.get("prompt"), dict):
        try:
            top_n = int(chat["prompt"].get("top_n") or 5)
        except Exception:
            top_n = 5
    dataset_ids = _resolve_chat_dataset_ids(chat)
    top_n = max(1, min(top_n, 20))

    intent = _classify_chat_intent(question)
    bypass_rag = intent.get("intent") == "smalltalk"

    if bypass_rag:
        yield from _general_chat_answer_stream(question, history_messages)
        return

    # ── Phase 1: Query Routing Agent — determine retrieval mode ──
    rag_mode = "naive"
    try:
        rag_mode = _classify_rag_mode(question).get("mode", "naive")
    except Exception:
        rag_mode = "naive"

    trace_request_id = str(request_id or uuid.uuid4().hex)

    # ── Phase 4: Multi-Agent Collaboration (complex queries only, streaming) ──
    # Disabled by default with GLM-4-9B / smaller models — the model often
    # ignores tool-calling instructions.  Set LOCAL_RAG_MULTI_AGENT_ENABLED=1
    # to re-enable when using a more capable model (GPT-4, Claude, etc.).
    multi_agent_enabled = _parse_bool_env("LOCAL_RAG_MULTI_AGENT_ENABLED", False)
    if multi_agent_enabled and dataset_ids and not bypass_rag:
        multi_tokens = 0
        multi_has_content = False
        multi_error = None
        for ev in _multi_agent_completion_stream(
            chat_id=chat_id,
            question=question,
            dataset_ids=dataset_ids,
            history_messages=history_messages,
            rag_mode=rag_mode,
            top_n=top_n,
            request_id=trace_request_id,
        ):
            if ev.get("done"):
                if ev.get("error"):
                    multi_error = ev["error"]
                else:
                    yield ev
            elif ev.get("token"):
                multi_tokens += 1
                multi_has_content = True
                yield {"token": ev["token"], "done": False}
            # skip empty/unknown events
        if multi_has_content:
            return  # Multi-agent produced output — done
        if multi_error:
            _CHAT_TRACE_LOGGER.warning(
                "Multi-agent failed (will fall back to Phase 1): %s",
                str(multi_error)[:300],
            )

    # ── Phase 2: ReAct Agent (multi-step reasoning, streaming) ──
    # Disabled by default with GLM-4-9B / smaller models — see Phase 4 note above.
    agent_enabled = _parse_bool_env("LOCAL_RAG_AGENT_ENABLED", False)
    if agent_enabled and dataset_ids:
        agent_tokens = 0
        agent_has_content = False
        agent_error = None
        for ev in _agent_chat_completion_stream(
            chat_id=chat_id,
            question=question,
            dataset_ids=dataset_ids,
            history_messages=history_messages,
            rag_mode=rag_mode,
            top_n=top_n,
            request_id=trace_request_id,
        ):
            if ev.get("done"):
                if ev.get("error"):
                    agent_error = ev["error"]
                else:
                    yield ev
            elif ev.get("token"):
                agent_tokens += 1
                agent_has_content = True
                yield {"token": ev["token"], "done": False}
            # skip empty/unknown events
        if agent_has_content:
            return  # Agent produced output — done
        if agent_error:
            _CHAT_TRACE_LOGGER.warning(
                "ReAct agent failed (will fall back to Phase 1): %s",
                str(agent_error)[:300],
            )

    # ── Query rewriting ──
    rewrite_meta = None
    rewrite_enabled = _parse_bool_env("QUERY_REWRITE_ENABLED", True)
    if rewrite_enabled and dataset_ids:
        try:
            rewrite_fn = _get_query_rewriter()
            if rewrite_fn:
                rewrite_meta = rewrite_fn(history_messages, question)
        except Exception:
            pass

    # ── Retrieval ──
    if rewrite_meta and rewrite_meta.get("strategy") == "decompose":
        sub_queries = rewrite_meta.get("queries", [question])
        all_results = []
        for sq in sub_queries:
            items = _collect_context(sq, dataset_ids, top_n=max(top_n, 5), force_strict=True)
            if items:
                all_results.append(items)
        if not all_results and dataset_ids:
            all_results.append(
                _collect_context(question, dataset_ids, top_n=top_n, force_strict=False)
            )
        from .query_rewriter import _merge_and_dedup_results
        context_items = _merge_and_dedup_results(all_results, top_k=top_n)
        if not context_items:
            context_items = _collect_context(question, dataset_ids, top_n=top_n, force_strict=False)
    else:
        search_query = question
        if rewrite_meta and rewrite_meta.get("queries"):
            search_query = rewrite_meta["queries"][0]

        # ── Phase 1: Query Routing Agent — route to appropriate collector ──
        if rag_mode in ("light", "mini"):
            context_items = _collect_context_via_minirag(
                search_query, dataset_ids, top_n=top_n, mode=rag_mode
            )
            if not context_items and dataset_ids:
                context_items = _collect_context(
                    search_query, dataset_ids, top_n=top_n, force_strict=False
                )
        else:
            context_items = _collect_context(search_query, dataset_ids, top_n=top_n, force_strict=True)
            if not context_items and dataset_ids:
                context_items = _collect_context(search_query, dataset_ids, top_n=top_n, force_strict=False)

    # ── Stream LLM answer ──
    yield from _llm_answer_stream(question, context_items, chat, history_messages)


def chat_completion_local(chat_id, messages, session_id=None, stream=False, request_id=None):
    if not messages:
        payload = {"code": -1, "message": "No messages provided", "data": {"answer": ""}}
        return _LocalResponse(payload, status_code=400)
    chat = _find_chat(chat_id)
    if not chat:
        payload = {"code": -1, "message": "Chat not found", "data": {"answer": ""}}
        return _LocalResponse(payload, status_code=404)
    question = (messages[-1] or {}).get("content", "")
    # 提取对话历史（最后一条之前的所有消息），用于实现多轮记忆
    history_messages = messages[:-1] if len(messages) > 1 else []
    top_n = 5
    if isinstance(chat.get("prompt"), dict):
        try:
            top_n = int(chat["prompt"].get("top_n") or 5)
        except Exception:
            top_n = 5
    dataset_ids = _resolve_chat_dataset_ids(chat)
    top_n = max(1, min(top_n, 20))
    trace_request_id = str(request_id or uuid.uuid4().hex)
    trace_started = time.perf_counter()
    intent = _classify_chat_intent(question)
    bypass_rag = intent.get("intent") == "smalltalk"
    retrieval_elapsed_ms = 0
    llm_elapsed_ms = 0
    rewrite_meta = None  # populated when query rewriting is active
    # ── Phase 1: Query Routing Agent — determine retrieval mode ──
    rag_mode = "naive"
    if not bypass_rag:
        try:
            rag_mode = _classify_rag_mode(question).get("mode", "naive")
            _CHAT_TRACE_LOGGER.info(
                "chat_trace %s",
                json.dumps(
                    {
                        "request_id": trace_request_id,
                        "chat_id": chat_id,
                        "event": "router_decision",
                        "rag_mode": rag_mode,
                        "question_preview": question[:120],
                    },
                    ensure_ascii=False,
                ),
            )
        except Exception:
            rag_mode = "naive"
    if bypass_rag:
        llm_started = time.perf_counter()
        answer = _general_chat_answer(question, history_messages)
        llm_elapsed_ms = int((time.perf_counter() - llm_started) * 1000)
        total_elapsed_ms = int((time.perf_counter() - trace_started) * 1000)
        _CHAT_TRACE_LOGGER.info(
            "chat_trace %s",
            json.dumps(
                {
                    "request_id": trace_request_id,
                    "chat_id": chat_id,
                    "bypass_rag": True,
                    "retrieval_ms": retrieval_elapsed_ms,
                    "llm_ms": llm_elapsed_ms,
                    "total_ms": total_elapsed_ms,
                    "context_count": 0,
                },
                ensure_ascii=False,
            ),
        )
        payload = {"code": 0, "data": {"answer": answer, "reference": [], "session_id": session_id, "request_id": trace_request_id}}
        return _LocalResponse(payload, status_code=200)

    # ── Phase 4: Multi-Agent Collaboration (complex queries only) ──
    multi_agent_enabled = _parse_bool_env("LOCAL_RAG_MULTI_AGENT_ENABLED", True)
    if multi_agent_enabled and dataset_ids and not bypass_rag:
        multi_result = _multi_agent_completion(
            chat_id=chat_id,
            question=question,
            dataset_ids=dataset_ids,
            history_messages=history_messages,
            rag_mode=rag_mode,
            top_n=top_n,
            request_id=trace_request_id,
        )
        if multi_result is not None:
            multi_answer = multi_result.get("answer", "")
            multi_refs = multi_result.get("references", [])
            total_elapsed_ms = int((time.perf_counter() - trace_started) * 1000)
            _CHAT_TRACE_LOGGER.info(
                "chat_trace %s",
                json.dumps(
                    {
                        "request_id": trace_request_id,
                        "chat_id": chat_id,
                        "bypass_rag": False,
                        "multi_agent": True,
                        "complexity_score": multi_result.get("complexity_score", 0),
                        "specialists": len(multi_result.get("specialist_results", [])),
                        "critic_ran": multi_result.get("critic_feedback") is not None,
                        "rag_mode": rag_mode,
                        "references": len(multi_refs),
                        "total_ms": total_elapsed_ms,
                    },
                    ensure_ascii=False,
                ),
            )
            payload = {
                "code": 0,
                "data": {
                    "answer": multi_answer,
                    "reference": multi_refs,
                    "session_id": session_id,
                    "request_id": trace_request_id,
                    "multi_agent": True,
                    "specialist_count": len(multi_result.get("specialist_results", [])),
                    "verification": multi_result.get("verification", {}),
                },
            }
            return _LocalResponse(payload, status_code=200)
        # Multi-agent skipped or failed — continue to Phase 2

    # ── Phase 2: ReAct Agent (multi-step reasoning) ──
    agent_enabled = _parse_bool_env("LOCAL_RAG_AGENT_ENABLED", True)
    if agent_enabled and dataset_ids:
        agent_result = _agent_chat_completion(
            chat_id=chat_id,
            question=question,
            dataset_ids=dataset_ids,
            history_messages=history_messages,
            rag_mode=rag_mode if not bypass_rag else "naive",
            top_n=top_n,
            request_id=trace_request_id,
        )
        if agent_result is not None:
            agent_answer = agent_result.get("answer", "")
            agent_refs = agent_result.get("references", [])
            agent_tool_calls = agent_result.get("tool_calls", [])
            total_elapsed_ms = int((time.perf_counter() - trace_started) * 1000)
            _CHAT_TRACE_LOGGER.info(
                "chat_trace %s",
                json.dumps(
                    {
                        "request_id": trace_request_id,
                        "chat_id": chat_id,
                        "bypass_rag": False,
                        "agent_mode": True,
                        "rag_mode": rag_mode,
                        "tool_calls": len(agent_tool_calls),
                        "references": len(agent_refs),
                        "total_ms": total_elapsed_ms,
                    },
                    ensure_ascii=False,
                ),
            )
            payload = {
                "code": 0,
                "data": {
                    "answer": agent_answer,
                    "reference": agent_refs,
                    "session_id": session_id,
                    "request_id": trace_request_id,
                    "agent_tool_calls": len(agent_tool_calls),
                },
            }
            return _LocalResponse(payload, status_code=200)
        # Agent failed — continue with Phase 1 static pipeline below

    retrieval_started = time.perf_counter()

    # ── Query rewriting (history completion / decomposition / HyDE) ──
    rewrite_enabled = _parse_bool_env("QUERY_REWRITE_ENABLED", True)
    if rewrite_enabled and dataset_ids:
        try:
            rewrite_fn = _get_query_rewriter()
            if rewrite_fn:
                rewrite_meta = rewrite_fn(history_messages, question)
        except Exception:
            rewrite_meta = None

    if rewrite_meta and rewrite_meta.get("strategy") == "decompose":
        # Multi-query retrieval: decompose → search each → merge → rerank
        sub_queries = rewrite_meta.get("queries", [question])
        all_results = []
        for sq in sub_queries:
            items = _collect_context(sq, dataset_ids, top_n=max(top_n, 5), force_strict=True)
            if items:
                all_results.append(items)
        if not all_results and dataset_ids:
            # Fallback: try non-strict mode on the original query
            all_results.append(
                _collect_context(question, dataset_ids, top_n=top_n, force_strict=False)
            )
        from .query_rewriter import _merge_and_dedup_results

        context_items = _merge_and_dedup_results(all_results, top_k=top_n)
        if not context_items:
            # Final fallback: direct retrieval on original query
            context_items = _collect_context(
                question, dataset_ids, top_n=top_n, force_strict=False
            )
    else:
        # Single-query retrieval (history rewrite or HyDE or no rewrite)
        search_query = question
        if rewrite_meta and rewrite_meta.get("queries"):
            search_query = rewrite_meta["queries"][0]

        # ── Phase 1: Query Routing Agent — route to appropriate collector ──
        if rag_mode in ("light", "mini"):
            context_items = _collect_context_via_minirag(
                search_query, dataset_ids, top_n=top_n, mode=rag_mode
            )
            if not context_items and dataset_ids:
                # Graph retrieval failed — fall back to naive vector
                context_items = _collect_context(
                    search_query, dataset_ids, top_n=top_n, force_strict=False
                )
        else:
            context_items = _collect_context(
                search_query, dataset_ids, top_n=top_n, force_strict=True
            )
            if not context_items and dataset_ids:
                context_items = _collect_context(
                    search_query, dataset_ids, top_n=top_n, force_strict=False
                )

    retrieval_elapsed_ms = int((time.perf_counter() - retrieval_started) * 1000)
    llm_started = time.perf_counter()
    answer = _llm_answer(question, context_items, chat, history_messages)
    llm_elapsed_ms = int((time.perf_counter() - llm_started) * 1000)

    # ── Phase 3: Self-Reflection & Verification ──
    verifier_meta: dict = {}
    if answer and context_items and _parse_bool_env("LOCAL_RAG_VERIFIER_ENABLED", True):
        try:
            from .answer_verifier import get_verifier
            verifier = get_verifier()
            if verifier.enabled:
                verify_result = verifier.verify(question, answer, context_items)
                verifier_meta = {
                    "overall_score": verify_result.overall_score,
                    "faithfulness": verify_result.faithfulness_score,
                    "completeness": verify_result.completeness_score,
                    "passed": verify_result.passed(),
                    "issues": verify_result.issues,
                }
                if not verify_result.passed() and verify_result.needs_regeneration:
                    corrected = verifier.correct(question, answer, context_items, verify_result.issues)
                    if corrected:
                        answer = corrected
                        verifier_meta["corrected"] = True
                        llm_elapsed_ms += verify_result.elapsed_ms
        except Exception:
            pass  # Verifier failure should never break the chat

    references = [
        {
            "dataset_id": x.get("dataset_id"),
            "document_id": x.get("doc_id"),
            "document_name": x.get("doc_name"),
            "score": x.get("score"),
        }
        for x in context_items
    ]
    total_elapsed_ms = int((time.perf_counter() - trace_started) * 1000)
    _CHAT_TRACE_LOGGER.info(
        "chat_trace %s",
        json.dumps(
            {
                "request_id": trace_request_id,
                "chat_id": chat_id,
                "bypass_rag": False,
                "retrieval_ms": retrieval_elapsed_ms,
                "llm_ms": llm_elapsed_ms,
                "total_ms": total_elapsed_ms,
                "context_count": len(context_items),
            },
            ensure_ascii=False,
        ),
    )
    payload = {"code": 0, "data": {"answer": answer, "reference": references, "session_id": session_id, "request_id": trace_request_id}}
    return _LocalResponse(payload, status_code=200)
