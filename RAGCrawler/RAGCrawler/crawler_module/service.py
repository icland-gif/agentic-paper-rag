import json
import os
import re
import threading
import time
import weakref
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import watchdog
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler, FileCreatedEvent, FileModifiedEvent
    WATCHDOG_AVAILABLE = True
except ImportError:
    WATCHDOG_AVAILABLE = False

from openai import OpenAI

from .engines import CrawlEngineContext, MdpiAccessDeniedError, engine_registry
from .scheduler import build_scheduler_from_request, resolve_output_dir_from_request
from .task_state import task_state
from knowledge_qa_system.config import crawl_config, data_cleaning_config


class FileChangeTracker:
    """基于文件监控的下载计数追踪器，替代轮询扫描"""

    _instances: weakref.WeakSet = weakref.WeakSet()
    _lock = threading.Lock()

    def __init__(self, watch_dir: str, extensions: Tuple[str, ...] = (".pdf",)):
        self._watch_dir = Path(watch_dir) if watch_dir else None
        self._extensions = extensions
        self._count = 0
        self._count_lock = threading.Lock()
        self._observed_files: Set[str] = set()
        self._observer: Optional[Observer] = None
        self._handler: Optional[FileSystemEventHandler] = None
        self._started = False

        if WATCHDOG_AVAILABLE and self._watch_dir and self._watch_dir.is_dir():
            self._initial_scan()
            self._start_watcher()

        with FileChangeTracker._lock:
            FileChangeTracker._instances.add(self)

    def _initial_scan(self) -> None:
        if not self._watch_dir:
            return
        count = 0
        for path in self._watch_dir.rglob("*"):
            if path.is_file() and path.suffix.lower() in self._extensions:
                count += 1
                self._observed_files.add(str(path))
        with self._count_lock:
            self._count = count

    def _start_watcher(self) -> None:
        if not WATCHDOG_AVAILABLE or not self._watch_dir:
            return

        class _Handler(FileSystemEventHandler):
            def __init__(weak_self, tracker):
                weak_self._tracker = tracker

            def on_created(weak_self, event):
                if not event.is_directory and isinstance(event, FileCreatedEvent):
                    path = Path(event.src_path)
                    if path.suffix.lower() in weak_self._tracker._extensions:
                        with weak_self._tracker._count_lock:
                            if event.src_path not in weak_self._tracker._observed_files:
                                weak_self._tracker._observed_files.add(event.src_path)
                                weak_self._tracker._count += 1

            def on_modified(weak_self, event):
                if not event.is_directory and isinstance(event, FileModifiedEvent):
                    path = Path(event.src_path)
                    if path.suffix.lower() in weak_self._tracker._extensions:
                        with weak_self._tracker._count_lock:
                            if event.src_path not in weak_self._tracker._observed_files:
                                weak_self._tracker._observed_files.add(event.src_path)
                                weak_self._tracker._count += 1

            def on_deleted(weak_self, event):
                if not event.is_directory:
                    with weak_self._tracker._count_lock:
                        if event.src_path in weak_self._tracker._observed_files:
                            weak_self._tracker._observed_files.discard(event.src_path)
                            weak_self._tracker._count = max(0, weak_self._tracker._count - 1)

        self._handler = _Handler(self)
        self._observer = Observer()
        self._observer.schedule(self._handler, str(self._watch_dir), recursive=True)
        self._observer.daemon = True
        self._observer.start()
        self._started = True

    def get_count(self) -> int:
        with self._count_lock:
            return self._count

    def stop(self) -> None:
        if self._observer:
            self._observer.stop()
            self._observer.join(timeout=2)
            self._started = False

    @classmethod
    def get_or_create(cls, task_id: str, watch_dir: str) -> Tuple[Optional["FileChangeTracker"], bool]:
        """获取或创建追踪器，返回 (tracker, is_new)"""
        if not WATCHDOG_AVAILABLE:
            return None, False

        watch_path = Path(watch_dir) if watch_dir else None
        if not watch_path or not watch_path.is_dir():
            return None, False

        with cls._lock:
            for inst in cls._instances:
                if inst._watch_dir == watch_path:
                    return inst, False

        new_tracker = cls(watch_dir)
        return new_tracker, True

    def __del__(self):
        self.stop()


CRAWL_TASKS: Dict[str, Dict[str, Any]] = {}
CRAWL_TASKS_LOCK = threading.Lock()
TASK_GROUPS: Dict[str, Dict[str, Any]] = {}
TASK_GROUPS_LOCK = threading.Lock()
FINAL_TASK_STATES = {"completed", "failed", "stopped"}
PAUSABLE_STATES = {"running", "waiting"}
RESUMABLE_STATES = {"paused"}

TASK_RETENTION_SECONDS = crawl_config.TASK_RETENTION_SECONDS
MAX_FINISHED_TASKS_KEEP = crawl_config.MAX_FINISHED_TASKS_KEEP
TASK_LOG_TAIL_LIMIT = crawl_config.TASK_LOG_TAIL_LIMIT
TASK_RESULT_TAIL_LIMIT = crawl_config.TASK_RESULT_TAIL_LIMIT
GROUP_RETENTION_SECONDS = crawl_config.GROUP_RETENTION_SECONDS
MAX_FINISHED_GROUPS_KEEP = crawl_config.MAX_FINISHED_GROUPS_KEEP
MAX_AUTO_WORKERS = crawl_config.MAX_AUTO_WORKERS
TASK_EXECUTOR_MAX_WORKERS = crawl_config.TASK_EXECUTOR_MAX_WORKERS
TASK_EXECUTOR_PENDING_LIMIT = crawl_config.TASK_EXECUTOR_PENDING_LIMIT
TASK_RUNTIME_SAMPLE_LIMIT = crawl_config.TASK_RUNTIME_SAMPLE_LIMIT

TASK_EXECUTOR_LOCK = threading.Lock()
TASK_EXECUTOR_PENDING = 0
TASK_EXECUTOR_RUNNING = 0
TASK_EXECUTOR_ENQUEUE_SEQ = 0
TASK_EXECUTOR_STARTED_SEQ = 0
TASK_RUNTIME_SAMPLES: List[float] = []
TASK_EXECUTOR = ThreadPoolExecutor(
    max_workers=TASK_EXECUTOR_MAX_WORKERS,
    thread_name_prefix="crawl-task",
)


class TaskValidationError(Exception):
    pass


class KeywordLoadError(Exception):
    pass


class EngineExecutionError(Exception):
    pass


def _get_task_from_storage(task_id: str) -> Optional[Dict[str, Any]]:
    if task_state.is_redis_enabled:
        return task_state.get_task(task_id)
    with CRAWL_TASKS_LOCK:
        return CRAWL_TASKS.get(task_id)


def _set_task_to_storage(task_id: str, task_data: Dict[str, Any]) -> None:
    if task_state.is_redis_enabled:
        task_state.set_task(task_id, task_data)
    else:
        with CRAWL_TASKS_LOCK:
            CRAWL_TASKS[task_id] = task_data


def _delete_task_from_storage(task_id: str) -> None:
    if task_state.is_redis_enabled:
        task_state.delete_task(task_id)
    else:
        with CRAWL_TASKS_LOCK:
            CRAWL_TASKS.pop(task_id, None)


def _iter_tasks_from_storage():
    if task_state.is_redis_enabled:
        return task_state.get_all_tasks()
    with CRAWL_TASKS_LOCK:
        return dict(CRAWL_TASKS)


def _get_group_from_storage(group_id: str) -> Optional[Dict[str, Any]]:
    if task_state.is_redis_enabled:
        return task_state.get_group(group_id)
    with TASK_GROUPS_LOCK:
        return TASK_GROUPS.get(group_id)


def _set_group_to_storage(group_id: str, group_data: Dict[str, Any]) -> None:
    if task_state.is_redis_enabled:
        task_state.set_group(group_id, group_data)
    else:
        with TASK_GROUPS_LOCK:
            TASK_GROUPS[group_id] = group_data


def _delete_group_from_storage(group_id: str) -> None:
    if task_state.is_redis_enabled:
        task_state.delete_group(group_id)
    else:
        with TASK_GROUPS_LOCK:
            TASK_GROUPS.pop(group_id, None)


def _iter_groups_from_storage():
    if task_state.is_redis_enabled:
        return task_state.get_all_groups()
    with TASK_GROUPS_LOCK:
        return dict(TASK_GROUPS)


def get_default_crawled_dir() -> str:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_dir, "knowledge_qa_system", "data", "crawled_papers")


def parse_bool(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ["1", "true", "yes", "on"]


def normalize_request_data(req_data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    req_data = req_data or {}
    if not isinstance(req_data, dict):
        return {}
    normalized = {}
    for k, v in req_data.items():
        if isinstance(v, list) and len(v) == 1:
            normalized[k] = v[0]
        else:
            normalized[k] = v
    return normalized


def _now_ms() -> int:
    return int(time.time() * 1000)


def _record_task_runtime_seconds(runtime_seconds: float):
    safe_seconds = max(0.0, float(runtime_seconds or 0.0))
    with TASK_EXECUTOR_LOCK:
        TASK_RUNTIME_SAMPLES.append(safe_seconds)
        if len(TASK_RUNTIME_SAMPLES) > TASK_RUNTIME_SAMPLE_LIMIT:
            del TASK_RUNTIME_SAMPLES[:-TASK_RUNTIME_SAMPLE_LIMIT]


def _append_task_log(task: Dict[str, Any], message: str):
    logs = task.setdefault("logs", [])
    logs.append(str(message or ""))
    if len(logs) > TASK_LOG_TAIL_LIMIT:
        task["logs"] = logs[-TASK_LOG_TAIL_LIMIT:]


def _append_task_result(task: Dict[str, Any], item: Any):
    results = task.setdefault("results", [])
    results.append(item)
    if len(results) > TASK_RESULT_TAIL_LIMIT:
        task["results"] = results[-TASK_RESULT_TAIL_LIMIT:]


def _mark_task_finished(task: Dict[str, Any]):
    ts = _now_ms()
    task["updated_at"] = ts
    task["finished_at"] = ts


def _touch_group(group: Dict[str, Any]):
    group["updated_at"] = _now_ms()


def _mark_group_finished(group: Dict[str, Any]):
    ts = _now_ms()
    group["updated_at"] = ts
    group["finished_at"] = ts


def _get_group_lock(group: Dict[str, Any]):
    lock_obj = group.get("lock") if isinstance(group, dict) else None
    if hasattr(lock_obj, "acquire") and hasattr(lock_obj, "release"):
        return lock_obj
    return TASK_GROUPS_LOCK


def create_task(task_id: str):
    now_ts = _now_ms()
    task_data = {
        "task_id": task_id,
        "status": "initializing",
        "current_engine": None,
        "created_at": now_ts,
        "updated_at": now_ts,
        "finished_at": None,
        "progress": {
            "total_keywords": 0,
            "processed_keywords": 0,
            "current_keyword": "",
            "current_paper_count": 0,
            "total_papers_downloaded": 0,
            "task_total_papers_downloaded": 0,
            "total_expected_papers": 0,
            "per_keyword_expected": 0,
            "current_status_msg": "Initializing...",
            "enable_data_cleaning": False,
            "cleaning_total": 0,
            "cleaning_done": 0,
            "cleaning_kept": 0,
            "cleaning_removed": 0,
            "cleaning_results": [],
            "last_cleaning_result": None,
            "engine_total": 0,
            "engine_done": 0,
            "current_engine_name": "",
            "extractor_id": "",
            "group_id": "",
            "group_limit": 0,
            "group_downloaded": 0,
            "group_downloaded_disk": 0,
            "error_count": 0,
            "engine_progress_current": 0,
            "engine_progress_total": 0,
        },
        "logs": [],
        "results": [],
    }
    _set_task_to_storage(task_id, task_data)


def build_task_snapshot(task_id: str) -> Optional[Dict[str, Any]]:
    with TASK_EXECUTOR_LOCK:
        pending_now = int(TASK_EXECUTOR_PENDING)
        running_now = int(TASK_EXECUTOR_RUNNING)
        started_seq_now = int(TASK_EXECUTOR_STARTED_SEQ)
        avg_runtime_seconds = float(sum(TASK_RUNTIME_SAMPLES) / len(TASK_RUNTIME_SAMPLES)) if TASK_RUNTIME_SAMPLES else 0.0
    task = _get_task_from_storage(task_id)
    if not task:
        return None
    progress = dict(task.get("progress") or {})
    group_id = str(progress.get("group_id") or "").strip()
    if group_id:
        group_snapshot = get_task_group_snapshot(group_id)
        if group_snapshot:
            progress["group_limit"] = int(group_snapshot.get("limit", progress.get("group_limit", 0)) or 0)
            progress["group_downloaded"] = int(group_snapshot.get("downloaded", progress.get("group_downloaded", 0)) or 0)
            progress["group_downloaded_disk"] = int(group_snapshot.get("disk_downloaded", progress.get("group_downloaded_disk", 0)) or 0)
    expected_total = int(progress.get("total_expected_papers", 0) or progress.get("per_keyword_expected", 0) or 0)
    expected_total = max(1, expected_total)
    task_downloaded = int(progress.get("task_total_papers_downloaded", 0) or progress.get("total_papers_downloaded", 0) or 0)
    group_downloaded_disk = int(progress.get("group_downloaded_disk", 0) or 0)
    group_limit = int(progress.get("group_limit", 0) or 0)
    if group_limit > 0:
        real_target = max(expected_total, group_limit)
    else:
        real_target = expected_total
    real_saved = max(0, task_downloaded, group_downloaded_disk)
    progress["real_saved"] = int(real_saved)
    progress["real_target"] = int(max(1, real_target))
    progress["real_progress_pct"] = float(min(100.0, (real_saved / max(1, real_target)) * 100.0))
    queue_waiting = bool(progress.get("queue_waiting"))
    queue_seq = int(progress.get("queue_seq") or 0)
    queue_ahead = 0
    queue_rounds = 0
    if queue_waiting and queue_seq > 0:
        queue_ahead = max(0, queue_seq - started_seq_now - 1)
        queue_rounds = (queue_ahead // max(1, TASK_EXECUTOR_MAX_WORKERS)) + (1 if queue_ahead > 0 else 0)
    wait_seconds_estimated = int(max(0, round(queue_rounds * avg_runtime_seconds)))
    progress["queue_pending_now"] = pending_now
    progress["queue_running_now"] = running_now
    progress["queue_ahead"] = queue_ahead
    progress["queue_wait_rounds"] = queue_rounds
    progress["queue_wait_seconds_estimated"] = wait_seconds_estimated
    progress["queue_avg_runtime_seconds"] = int(max(0, round(avg_runtime_seconds)))
    logs = list(task.get("logs") or [])
    results = list(task.get("results") or [])
    return {
        "task_id": task_id,
        "status": str(task.get("status") or "unknown"),
        "created_at": task.get("created_at"),
        "updated_at": task.get("updated_at"),
        "finished_at": task.get("finished_at"),
        "progress": progress,
        "logs_count": len(logs),
        "results_count": len(results),
        "logs_tail": logs[-10:],
        "results_tail": results[-5:],
    }


def cleanup_finished_tasks(retention_seconds: int = TASK_RETENTION_SECONDS) -> int:
    now_ms = _now_ms()
    expire_before = now_ms - (max(60, int(retention_seconds)) * 1000)
    removed = 0
    finished_rows = []
    all_tasks = _iter_tasks_from_storage()
    for task_id, task in all_tasks.items():
        status = str(task.get("status") or "")
        if status in FINAL_TASK_STATES:
            finished_at = int(task.get("finished_at") or task.get("updated_at") or task.get("created_at") or 0)
            finished_rows.append((task_id, finished_at))
    expired_ids = [task_id for task_id, finished_at in finished_rows if finished_at and finished_at <= expire_before]
    for task_id in expired_ids:
        _delete_task_from_storage(task_id)
        removed += 1
    finished_rows = [(task_id, finished_at) for task_id, finished_at in finished_rows if task_id in _iter_tasks_from_storage()]
    if len(finished_rows) > MAX_FINISHED_TASKS_KEEP:
        finished_rows.sort(key=lambda row: row[1])
        overflow = len(finished_rows) - MAX_FINISHED_TASKS_KEEP
        for task_id, _ in finished_rows[:overflow]:
            _delete_task_from_storage(task_id)
            removed += 1
    return removed


def get_or_create_task_group(group_id: str, group_limit: int):
    normalized_limit = max(1, int(group_limit or 1))
    now_ts = _now_ms()
    group = _get_group_from_storage(group_id)
    if group is None:
        group = {
            "limit": normalized_limit,
            "downloaded": 0,
            "disk_downloaded": 0,
            "disk_output_dir": "",
            "disk_baseline": 0,
            "task_ids": set(),
            "status": "running",
            "lock": threading.Lock(),
            "created_at": now_ts,
            "updated_at": now_ts,
            "finished_at": None,
        }
        _set_group_to_storage(group_id, group)
    else:
        group["limit"] = max(int(group.get("limit", normalized_limit)), normalized_limit)
        if not isinstance(group.get("task_ids"), set):
            group["task_ids"] = set(group.get("task_ids") or [])
        if not hasattr(group.get("lock"), "acquire"):
            group["lock"] = threading.Lock()
        group["updated_at"] = _now_ms()
        _set_group_to_storage(group_id, group)
    return group


def sync_group_disk_progress(group_id: str, output_dir: str = "") -> int:
    with TASK_GROUPS_LOCK:
        group = TASK_GROUPS.get(group_id)
    if not group:
        return 0
    output_dir = str(output_dir or "").strip()
    baseline_to_set = None
    with _get_group_lock(group):
        current_output_dir = str(group.get("disk_output_dir") or "").strip()
        if output_dir and not current_output_dir:
            baseline_to_set = _count_saved_pdf_files(output_dir)
    if baseline_to_set is not None:
        with _get_group_lock(group):
            current_output_dir = str(group.get("disk_output_dir") or "").strip()
            if output_dir and not current_output_dir:
                group["disk_output_dir"] = output_dir
                group["disk_baseline"] = int(baseline_to_set)
                current_output_dir = output_dir
                _touch_group(group)
    with _get_group_lock(group):
        scan_dir = str(group.get("disk_output_dir") or "").strip()
        baseline = int(group.get("disk_baseline", 0) or 0)
    if not scan_dir:
        return int(group.get("disk_downloaded", 0) or 0)
    current_count = _count_saved_pdf_files(scan_dir)
    disk_downloaded = max(0, current_count - baseline)
    with _get_group_lock(group):
        group["disk_downloaded"] = int(disk_downloaded)
        _touch_group(group)
        return int(group.get("disk_downloaded", 0) or 0)


def register_task_group_member(group_id: str, task_id: str):
    with TASK_GROUPS_LOCK:
        group = TASK_GROUPS.get(group_id)
    if not group:
        return
    with _get_group_lock(group):
        group["task_ids"].add(task_id)
        _touch_group(group)


def get_task_group_snapshot(group_id: str):
    with TASK_GROUPS_LOCK:
        group = TASK_GROUPS.get(group_id)
    if not group:
        return None
    with _get_group_lock(group):
        return {
            "limit": int(group.get("limit", 0) or 0),
            "downloaded": int(group.get("downloaded", 0) or 0),
            "disk_downloaded": int(group.get("disk_downloaded", 0) or 0),
            "status": str(group.get("status", "running")),
            "task_ids": list(group.get("task_ids", set())),
        }


def consume_group_quota(group_id: str, delta: int):
    if delta <= 0:
        snapshot = get_task_group_snapshot(group_id)
        if not snapshot:
            return 0, 0, False
        return 0, snapshot["downloaded"], snapshot["downloaded"] >= snapshot["limit"]
    with TASK_GROUPS_LOCK:
        group = TASK_GROUPS.get(group_id)
    if not group:
        return delta, 0, False
    with _get_group_lock(group):
        limit = int(group.get("limit", 0) or 0)
        downloaded = int(group.get("downloaded", 0) or 0)
        remaining = max(0, limit - downloaded)
        accepted = min(delta, remaining)
        downloaded += accepted
        group["downloaded"] = downloaded
        reached = downloaded >= limit
        if reached:
            group["status"] = "reached"
        _touch_group(group)
    return accepted, downloaded, reached


def stop_task_group(group_id: str, reason: str):
    with TASK_GROUPS_LOCK:
        group = TASK_GROUPS.get(group_id)
    if not group:
        return
    with _get_group_lock(group):
        task_ids = list(group.get("task_ids", set()))
        group["status"] = "stopping"
        _touch_group(group)
    for member_task_id in task_ids:
        member_task = CRAWL_TASKS.get(member_task_id)
        if not member_task:
            continue
        if member_task.get("status") in ["completed", "failed", "stopped"]:
            continue
        member_task["status"] = "stopping"
        member_task["progress"]["current_status_msg"] = reason
        member_engine = member_task.get("current_engine")
        if member_engine:
            try:
                member_engine.stop()
            except Exception:
                pass


def cleanup_finished_task_groups(retention_seconds: int = GROUP_RETENTION_SECONDS) -> int:
    now_ms = _now_ms()
    expire_before = now_ms - (max(60, int(retention_seconds)) * 1000)
    removed = 0
    finished_groups = []
    with TASK_GROUPS_LOCK:
        group_items = list(TASK_GROUPS.items())
    for group_id, group in group_items:
        with _get_group_lock(group):
            task_ids = list(group.get("task_ids", set()))
            active_exists = False
            failed_exists = False
            for task_id in task_ids:
                with CRAWL_TASKS_LOCK:
                    task = CRAWL_TASKS.get(task_id)
                if not task:
                    continue
                status = str(task.get("status") or "")
                if status not in FINAL_TASK_STATES:
                    active_exists = True
                    break
                if status == "failed":
                    failed_exists = True
            if active_exists:
                group["status"] = "running"
                group["finished_at"] = None
                _touch_group(group)
                continue
            current_status = str(group.get("status") or "running")
            if current_status == "stopping":
                group["status"] = "stopped"
            elif current_status != "reached":
                group["status"] = "failed" if failed_exists else "completed"
            if not group.get("finished_at"):
                _mark_group_finished(group)
            else:
                _touch_group(group)
            finished_at = int(group.get("finished_at") or group.get("updated_at") or 0)
            finished_groups.append((group_id, finished_at))
    remove_ids = [group_id for group_id, finished_at in finished_groups if finished_at and finished_at <= expire_before]
    if len(finished_groups) > MAX_FINISHED_GROUPS_KEEP:
        sorted_finished = sorted(finished_groups, key=lambda row: row[1])
        overflow = len(finished_groups) - MAX_FINISHED_GROUPS_KEEP
        remove_ids.extend([group_id for group_id, _ in sorted_finished[:overflow]])
    if remove_ids:
        dedup_ids = list(dict.fromkeys(remove_ids))
        with TASK_GROUPS_LOCK:
            for group_id in dedup_ids:
                if TASK_GROUPS.pop(group_id, None) is not None:
                    removed += 1
    return removed


def load_keywords(keywords_file_path):
    try:
        with open(keywords_file_path, "r", encoding="utf-8") as f:
            keywords = [line.strip() for line in f if line.strip()]
        return keywords, None
    except FileNotFoundError:
        return None, f"关键词文件不存在：{keywords_file_path}"
    except Exception as e:
        return None, f"加载关键词失败：{str(e)}"


def _count_saved_pdf_files(root_dir: str) -> int:
    if not root_dir or not os.path.isdir(root_dir):
        return 0
    total = 0
    for base, _, files in os.walk(root_dir):
        for name in files:
            if not str(name).lower().endswith(".pdf"):
                continue
            file_path = os.path.join(base, name)
            try:
                if os.path.getsize(file_path) > 0:
                    total += 1
            except OSError:
                continue
    return total


def _normalize_extracted_text(raw: str) -> str:
    text = str(raw or "").replace("\x00", " ").replace("\ufeff", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _extract_pdf_text_with_pypdf(pdf_path: str, max_pages: int = 5) -> str:
    import pypdf

    reader = pypdf.PdfReader(pdf_path)
    pages = reader.pages[:max_pages]
    chunks = []
    for page in pages:
        try:
            chunks.append(page.extract_text() or "")
        except Exception:
            continue
    return _normalize_extracted_text("\n".join(chunks))


def _extract_pdf_text_with_pymupdf(pdf_path: str, max_pages: int = 5) -> str:
    import fitz

    doc = fitz.open(pdf_path)
    try:
        chunks = []
        page_limit = min(max_pages, int(getattr(doc, "page_count", 0) or 0))
        for i in range(page_limit):
            try:
                chunks.append(doc.load_page(i).get_text("text") or "")
            except Exception:
                continue
        return _normalize_extracted_text("\n".join(chunks))
    finally:
        try:
            doc.close()
        except Exception:
            pass


def extract_pdf_abstract(pdf_path):
    text = ""
    try:
        text = _extract_pdf_text_with_pypdf(pdf_path, max_pages=5)
    except Exception:
        text = ""
    if not text:
        try:
            text = _extract_pdf_text_with_pymupdf(pdf_path, max_pages=5)
        except Exception:
            text = ""
    if not text:
        try:
            with open(pdf_path, "rb") as f:
                raw = f.read(300000)
            text = _normalize_extracted_text(raw.decode("latin-1", errors="ignore"))
        except Exception:
            text = ""
    text = _normalize_extracted_text(text)
    if not text:
        return ""
    m = re.search(
        r"(?is)\babstract\b[:\s\-]*(.+?)(?:\bkeywords?\b|\bindex terms\b|\bintroduction\b|\b1\.\s*introduction\b)",
        text,
    )
    if m:
        abstract = m.group(1).strip()
    else:
        abstract = text[:1800]
    return abstract[:2000]


def parse_keep_result(content):
    raw = (content or "").strip()
    if not raw:
        return False, "模型返回为空"
    try:
        parsed = json.loads(raw)
        keep = bool(parsed.get("keep", False))
        reason = str(parsed.get("reason", "")).strip()[:160]
        return keep, reason or ("相关" if keep else "不相关")
    except Exception:
        m = re.search(r"\{[\s\S]*\}", raw)
        if m:
            try:
                parsed = json.loads(m.group(0))
                keep = bool(parsed.get("keep", False))
                reason = str(parsed.get("reason", "")).strip()[:160]
                return keep, reason or ("相关" if keep else "不相关")
            except Exception:
                pass
    low = raw.lower()
    if "true" in low or "保留" in raw:
        return True, "模型判定为相关"
    return False, "模型判定为不相关"


def run_ai_cleaning(task, keyword, keyword_dir):
    pdf_files = []
    for name in sorted(os.listdir(keyword_dir)):
        if name.lower().endswith(".pdf"):
            pdf_files.append(os.path.join(keyword_dir, name))
    total = len(pdf_files)
    task["progress"]["cleaning_total"] += total
    if total == 0:
        return {"total": 0, "kept": 0, "removed": 0}
    api_key = os.getenv("DASHSCOPE_API_KEY") or os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("DASHSCOPE_BASE_URL") or os.getenv("OPENAI_API_BASE")
    model = (
        os.getenv("DATA_CLEAN_MODEL")
        or os.getenv("DASHSCOPE_MODEL")
        or os.getenv("LOCAL_RAG_CHAT_MODEL")
        or "qwen-turbo"
    )
    if not api_key:
        for pdf_path in pdf_files:
            task["progress"]["cleaning_done"] += 1
            task["progress"]["cleaning_kept"] += 1
            result_item = {"paper": os.path.basename(pdf_path), "keep": True, "reason": "未配置模型，默认保留"}
            task["progress"]["last_cleaning_result"] = result_item
            task["progress"]["cleaning_results"].append(result_item)
        return {"total": total, "kept": total, "removed": 0}
    client = OpenAI(api_key=api_key, base_url=base_url)
    kept = 0
    removed = 0
    for idx, pdf_path in enumerate(pdf_files, start=1):
        if task.get("status") in ["stopping", "stopped"]:
            break
        paper_name = os.path.basename(pdf_path)
        abstract = extract_pdf_abstract(pdf_path)
        task["progress"]["current_status_msg"] = f"清洗中: {paper_name} ({idx}/{total})"
        prompt = f"""
你是论文筛选助手。请根据研究方向判断论文是否保留。
研究方向关键词：{keyword}
论文文件名：{paper_name}
论文摘要：{abstract if abstract else '未成功提取摘要'}
请只输出JSON，不要解释：
{{"keep": true/false, "reason": "不超过30字"}}
"""
        keep = False
        reason = ""
        try:
            completion = client.chat.completions.create(model=model, messages=[{"role": "user", "content": prompt}], temperature=0.1)
            content = completion.choices[0].message.content if completion and completion.choices else ""
            keep, reason = parse_keep_result(content)
        except Exception as e:
            reason = f"AI异常: {str(e)[:80]}"
            keep = True
        if keep:
            kept += 1
        else:
            try:
                os.remove(pdf_path)
                removed += 1
            except Exception as e:
                reason = f"删除失败: {str(e)[:80]}"
                kept += 1
                keep = True
        task["progress"]["cleaning_done"] += 1
        task["progress"]["cleaning_kept"] += 1 if keep else 0
        task["progress"]["cleaning_removed"] += 0 if keep else 1
        result_item = {"paper": paper_name, "keep": keep, "reason": reason or ("相关" if keep else "不相关")}
        task["progress"]["last_cleaning_result"] = result_item
        task["progress"]["cleaning_results"].append(result_item)
        if len(task["progress"]["cleaning_results"]) > 30:
            task["progress"]["cleaning_results"] = task["progress"]["cleaning_results"][-30:]
    return {"total": total, "kept": kept, "removed": removed}


def stop_task(task_id: str):
    with CRAWL_TASKS_LOCK:
        task = CRAWL_TASKS.get(task_id)
        if not task:
            return False, "Task not found"
        if task["status"] in ["completed", "failed", "stopped"]:
            return True, "Task already finished"
        task["status"] = "stopping"
        task["progress"]["current_status_msg"] = "Stopping task..."
        active_engines = []
        current_engine = task.get("current_engine")
        if current_engine:
            active_engines.append(current_engine)
        for running_engine in (task.get("current_engines") or []):
            if running_engine and running_engine not in active_engines:
                active_engines.append(running_engine)
    for engine in active_engines:
        try:
            engine.stop()
        except Exception:
            pass
    with CRAWL_TASKS_LOCK:
        task = CRAWL_TASKS.get(task_id)
        if not task:
            return False, "Task not found"
        task["status"] = "stopped"
        task["progress"]["current_status_msg"] = "Task stopped by user"
        task["current_engine"] = None
        task["current_engines"] = []
        _mark_task_finished(task)
    return True, "Task stopped"


def pause_task(task_id: str) -> Tuple[bool, str]:
    with CRAWL_TASKS_LOCK:
        task = CRAWL_TASKS.get(task_id)
        if not task:
            return False, "Task not found"
        current_status = str(task.get("status") or "")
        if current_status not in PAUSABLE_STATES:
            return False, f"Task cannot be paused from status: {current_status}"
        task["status"] = "paused"
        task["progress"]["current_status_msg"] = "Task paused by user"
        task["paused_at"] = time.time()
        engine = task.get("current_engine")
    if engine:
        try:
            engine.stop()
        except Exception:
            pass
    return True, "Task paused"


def resume_task(task_id: str) -> Tuple[bool, str]:
    with CRAWL_TASKS_LOCK:
        task = CRAWL_TASKS.get(task_id)
        if not task:
            return False, "Task not found"
        current_status = str(task.get("status") or "")
        if current_status not in RESUMABLE_STATES:
            return False, f"Task cannot be resumed from status: {current_status}"
        previous_status = str(task.get("previous_status", "running"))
        task["status"] = previous_status if previous_status in PAUSABLE_STATES else "running"
        task["progress"]["current_status_msg"] = "Task resumed"
        task.pop("paused_at", None)
    return True, "Task resumed"


def get_task_status(task_id: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    with CRAWL_TASKS_LOCK:
        task = CRAWL_TASKS.get(task_id)
        if not task:
            return False, "Task not found", None
        return True, "ok", dict(task)


def _parse_int(value: Any, default: int, min_val: int = 0, max_val: int = 2147483647) -> int:
    try:
        return max(min_val, min(max_val, int(value)))
    except (TypeError, ValueError):
        return default


def _parse_bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _resolve_crawler_engines(crawler_engine: str, crawler_engines_raw: Any) -> List[str]:
    if isinstance(crawler_engines_raw, list):
        engines = [str(item).strip() for item in crawler_engines_raw if str(item).strip()]
    elif isinstance(crawler_engines_raw, str):
        engines = [s.strip() for s in re.split(r"[，,]+", crawler_engines_raw) if s.strip()]
    else:
        engines = []
    if not engines:
        engines = [str(crawler_engine).strip() or "default"]
    deduped = []
    for item in engines:
        if item and item not in deduped:
            deduped.append(item)
    return deduped or ["default"]


def _resolve_realtime_settings(req_data: Dict[str, Any]) -> Tuple[bool, bool, int]:
    enable_realtime_crawler = _parse_bool_value(req_data.get("enable_realtime_crawler"))
    realtime_settings = req_data.get("realtime_settings") if isinstance(req_data.get("realtime_settings"), dict) else {}
    realtime_update_only = _parse_bool_value(realtime_settings.get("update_only", False))
    realtime_daily_limit = _parse_int(realtime_settings.get("daily_limit", 10), default=10, min_val=1)
    return enable_realtime_crawler, realtime_update_only, realtime_daily_limit


def _parse_keywords_from_request(req_data: Dict[str, Any], keywords_file_path: str) -> List[str]:
    keys_inline = req_data.get("keywords") or req_data.get("keys")
    if keys_inline:
        if isinstance(keys_inline, str):
            keywords = [s.strip() for s in re.split(r"[，,]+", keys_inline) if s.strip()]
        elif isinstance(keys_inline, list):
            keywords = [str(s).strip() for s in keys_inline if str(s).strip()]
        else:
            keywords = []
    else:
        keywords, load_err = load_keywords(keywords_file_path)
        if load_err:
            raise KeywordLoadError(load_err)
    normalized = []
    seen = set()
    for raw_kw in keywords:
        clean_kw = re.sub(r"\s+", " ", str(raw_kw or "")).strip()
        if not clean_kw:
            continue
        key_norm = clean_kw.lower()
        if key_norm in seen:
            continue
        seen.add(key_norm)
        normalized.append(clean_kw)
    return normalized


class CrawlTaskContext:
    def __init__(self, task: Dict[str, Any], req_data: Dict[str, Any]):
        self.task = task
        self.req_data = req_data
        self.keywords: List[str] = []
        self.output_dir: str = ""
        self.domain: str = ""
        self.download_count: int = 100
        self.max_workers: int = 4
        self.max_page_retries: int = 3
        self.crawler_engines: List[str] = []
        self.crawl_group_id: str = ""
        self.crawl_group_limit: int = 0
        self.enable_data_cleaning: bool = False
        self.enable_realtime_crawler: bool = False
        self.realtime_update_only: bool = False
        self.realtime_daily_limit: int = 10
        self.crawl_scheduler = None
        self.task_download_baseline: int = 0
        self.effective_download_count: int = 100


def _initialize_task_context(task: Dict[str, Any], req_data: Dict[str, Any]) -> CrawlTaskContext:
    ctx = CrawlTaskContext(task, req_data)
    ctx.domain = str(req_data.get("domain", "")).strip()
    if not ctx.domain:
        raise TaskValidationError("领域不能为空")

    output_dir = resolve_output_dir_from_request(req_data, "")
    safe_domain = re.sub(r'[\\/*?:"<>|]', "_", ctx.domain)
    base_output_dir = output_dir if output_dir else get_default_crawled_dir()
    ctx.output_dir = os.path.join(base_output_dir, safe_domain)
    os.makedirs(ctx.output_dir, exist_ok=True)

    ctx.download_count = _parse_int(req_data.get("download_count", 100), default=100, min_val=1)
    cpu_count = max(1, int(os.cpu_count() or 1))
    auto_workers = min(MAX_AUTO_WORKERS, max(3, cpu_count * 2))
    max_workers_raw = req_data.get("max_workers", auto_workers)
    ctx.max_workers = _parse_int(max_workers_raw, default=auto_workers, min_val=1, max_val=MAX_AUTO_WORKERS)
    ctx.max_page_retries = _parse_int(req_data.get("max_page_retries", 3), default=3, min_val=0, max_val=10)

    crawler_engine = req_data.get("crawler_engine", "default")
    crawler_engines_raw = req_data.get("crawler_engines")
    ctx.crawler_engines = _resolve_crawler_engines(crawler_engine, crawler_engines_raw)

    ctx.crawl_group_id = str(req_data.get("crawl_group_id", "")).strip()
    ctx.crawl_group_limit = _parse_int(req_data.get("crawl_group_limit", ctx.download_count), default=ctx.download_count, min_val=1)

    ctx.enable_data_cleaning = _parse_bool_value(req_data.get("enable_data_cleaning"))
    ctx.enable_realtime_crawler, ctx.realtime_update_only, ctx.realtime_daily_limit = _resolve_realtime_settings(req_data)

    keywords_file_path = req_data.get(
        "keywords_file_path",
        os.path.join(os.path.dirname(get_default_crawled_dir()), "keywords", "keywords.txt")
    )
    ctx.keywords = _parse_keywords_from_request(req_data, keywords_file_path)
    if not ctx.keywords:
        raise TaskValidationError("No keywords to process")

    ctx.crawl_scheduler = build_scheduler_from_request(req_data)
    ctx.task["progress"]["extractor_id"] = _resolve_extractor_id(req_data)
    ctx.task["progress"]["enable_data_cleaning"] = ctx.enable_data_cleaning
    ctx.task["progress"]["domain"] = ctx.domain
    ctx.task["progress"]["download_output_dir"] = ctx.output_dir
    ctx.task["progress"]["selected_engines"] = ctx.crawler_engines
    ctx.task["progress"]["scheduler_enabled"] = True
    ctx.task["progress"]["engine_total"] = len(ctx.crawler_engines)
    ctx.task["progress"]["engine_done"] = 0
    ctx.task["progress"]["current_engine_name"] = ""

    if ctx.crawl_group_id:
        group = get_or_create_task_group(ctx.crawl_group_id, ctx.crawl_group_limit)
        register_task_group_member(ctx.crawl_group_id, task["task_id"])
        group_disk_downloaded = sync_group_disk_progress(ctx.crawl_group_id, ctx.output_dir)
        ctx.task["progress"]["group_id"] = ctx.crawl_group_id
        ctx.task["progress"]["group_limit"] = int(group.get("limit", ctx.crawl_group_limit))
        ctx.task["progress"]["group_downloaded"] = int(group.get("downloaded", 0))
        ctx.task["progress"]["group_downloaded_disk"] = int(group_disk_downloaded)
    else:
        ctx.task["progress"]["group_id"] = ""
        ctx.task["progress"]["group_limit"] = 0
        ctx.task["progress"]["group_downloaded"] = 0
        ctx.task["progress"]["group_downloaded_disk"] = 0

    ctx.effective_download_count = ctx.download_count
    if ctx.enable_realtime_crawler and "engine2" in ctx.crawler_engines:
        ctx.effective_download_count = min(ctx.download_count, ctx.realtime_daily_limit)

    if ctx.crawl_group_id:
        group_snapshot = get_task_group_snapshot(ctx.crawl_group_id)
        if group_snapshot:
            ctx.effective_download_count = max(1, int(group_snapshot["limit"]))
            ctx.task["progress"]["group_limit"] = ctx.effective_download_count
            ctx.task["progress"]["group_downloaded"] = int(group_snapshot["downloaded"])
            ctx.task["progress"]["group_downloaded_disk"] = int(group_snapshot.get("disk_downloaded", 0) or 0)

    ctx.task["progress"]["total_keywords"] = len(ctx.keywords)
    ctx.task["progress"]["per_keyword_expected"] = ctx.effective_download_count
    ctx.task["progress"]["total_expected_papers"] = ctx.effective_download_count
    ctx.task_download_baseline = _count_saved_pdf_files(ctx.output_dir)

    return ctx


def _create_progress_callback(task: Dict[str, Any], engine_name: str, refresh_fn: Any) -> Any:
    def progress_callback(current: int, total: int, title: str) -> None:
        title_text = str(title or "").strip()
        display_title = f"[{engine_name}] {title_text}" if title_text else f"[{engine_name}] 提取中..."
        current_value = max(0, int(current or 0))
        total_value = max(0, int(total or 0))
        task["progress"]["engine_progress_current"] = current_value
        task["progress"]["engine_progress_total"] = total_value
        refresh_fn(display_title, force=False)
    return progress_callback


def _execute_single_engine(
    engine_name: str,
    keyword: str,
    key_save_dir: str,
    ctx: CrawlTaskContext,
    task: Dict[str, Any],
    plan_item: Any,
    max_papers: int,
    refresh_fn: Any,
) -> Tuple[int, bool]:
    with CRAWL_TASKS_LOCK:
        task["progress"]["current_engine_name"] = engine_name
        task["progress"]["engine_progress_current"] = 0
        task["progress"]["engine_progress_total"] = 0
        engine_saved_before = int(task["progress"].get("task_total_papers_downloaded", 0) or 0)

    crawl_ctx = CrawlEngineContext(
        max_workers=ctx.max_workers,
        max_page_retries=ctx.max_page_retries,
        max_papers=max(1, int(max_papers or 1)),
        enable_realtime_crawler=ctx.enable_realtime_crawler,
        request_headers=plan_item.runtime.request_headers or {},
        ip_address=str(plan_item.runtime.ip_address or "").strip(),
    )

    engine_final = 0
    success = False
    engine = None

    try:
        engine = engine_registry.create(engine_name)
        progress_callback = _create_progress_callback(task, engine_name, refresh_fn)
        with CRAWL_TASKS_LOCK:
            running_engines = task.setdefault("current_engines", [])
            running_engines.append(engine)
            task["current_engine"] = engine
        result = engine.run(keyword, key_save_dir, crawl_ctx, progress_callback=progress_callback)
        with CRAWL_TASKS_LOCK:
            _append_task_result(task, result)
        if isinstance(result, dict):
            engine_final = max(0, int(result.get("count", 0) or 0))
        refresh_fn(f"[{engine_name}] 完成本轮抓取", force=True)
        success = True
    except MdpiAccessDeniedError as e:
        with CRAWL_TASKS_LOCK:
            _append_task_log(task, f"MDPI blocked for {keyword}: {str(e)}")
            task["progress"]["current_status_msg"] = f"MDPI不可用，切换引擎2: {keyword}"
        success = _execute_engine_fallback(ctx, task, keyword, key_save_dir, engine_saved_before, max_papers, refresh_fn)
    except Exception as e:
        raise EngineExecutionError(f"[{engine_name}] {str(e)}") from e
    finally:
        if engine is not None:
            with CRAWL_TASKS_LOCK:
                running_engines = task.get("current_engines") if isinstance(task.get("current_engines"), list) else []
                if engine in running_engines:
                    running_engines.remove(engine)
                if task.get("current_engine") is engine:
                    task["current_engine"] = running_engines[-1] if running_engines else None
        with CRAWL_TASKS_LOCK:
            task["progress"]["engine_done"] += 1
            task["progress"]["current_engine_name"] = ""
            task["progress"]["engine_progress_current"] = 0
            task["progress"]["engine_progress_total"] = 0

    return engine_final, success


def _execute_engine_fallback(
    ctx: CrawlTaskContext,
    task: Dict[str, Any],
    keyword: str,
    key_save_dir: str,
    engine_saved_before: int,
    remaining_for_task: int,
    refresh_fn: Any,
) -> bool:
    fallback_runtime = ctx.crawl_scheduler.next_runtime_for_engine("engine2", keyword)
    fallback_ctx = CrawlEngineContext(
        max_workers=ctx.max_workers,
        max_page_retries=ctx.max_page_retries,
        max_papers=remaining_for_task,
        enable_realtime_crawler=ctx.enable_realtime_crawler,
        request_headers=dict(fallback_runtime.request_headers or {}),
        ip_address=str(fallback_runtime.ip_address or "").strip(),
    )
    fallback_engine = engine_registry.create("engine2")
    progress_callback = _create_progress_callback(task, "engine2", refresh_fn)
    with CRAWL_TASKS_LOCK:
        running_engines = task.setdefault("current_engines", [])
        running_engines.append(fallback_engine)
        task["current_engine"] = fallback_engine
    fallback_result = fallback_engine.run(keyword, key_save_dir, fallback_ctx, progress_callback=progress_callback)
    fallback_result["engine"] = "engine2_fallback"
    with CRAWL_TASKS_LOCK:
        _append_task_result(task, fallback_result)
        running_engines = task.get("current_engines") if isinstance(task.get("current_engines"), list) else []
        if fallback_engine in running_engines:
            running_engines.remove(fallback_engine)
        if task.get("current_engine") is fallback_engine:
            task["current_engine"] = running_engines[-1] if running_engines else None
    refresh_fn("[engine2] 兜底抓取完成", force=True)
    return True


def _check_group_quota_and_update_task(ctx: CrawlTaskContext, task: Dict[str, Any]) -> bool:
    if not ctx.crawl_group_id:
        return True
    group_snapshot = get_task_group_snapshot(ctx.crawl_group_id)
    if group_snapshot:
        task["progress"]["group_downloaded"] = int(group_snapshot["downloaded"])
        task["progress"]["group_downloaded_disk"] = int(group_snapshot.get("disk_downloaded", 0) or 0)
        if int(group_snapshot["downloaded"]) >= int(group_snapshot["limit"]):
            task["status"] = "stopping"
            task["progress"]["current_status_msg"] = "已达到多引擎总篇数上限，准备停止任务"
            return False
    return True


def _process_keyword(
    idx: int,
    key: str,
    ctx: CrawlTaskContext,
    task: Dict[str, Any],
    refresh_fn: Any,
) -> bool:
    task["progress"]["processed_keywords"] = idx
    task["progress"]["current_keyword"] = key
    task["progress"]["current_paper_count"] = 0

    mode_text = []
    if ctx.enable_data_cleaning:
        mode_text.append("数据清洗")
    if ctx.enable_realtime_crawler:
        mode_text.append("实时爬虫")
        if ctx.realtime_update_only:
            mode_text.append("增量更新")
        mode_text.append(f"每日上限{ctx.effective_download_count}篇")

    task["progress"]["current_status_msg"] = f"Processing keyword: {key}" if not mode_text else f"Processing keyword: {key} ({' / '.join(mode_text)})"

    safe_key_folder = re.sub(r'[\\/*?:"<>|]', "_", key)
    key_save_dir = os.path.join(ctx.output_dir, safe_key_folder)
    os.makedirs(key_save_dir, exist_ok=True)

    current_keyword_scan_dir = key_save_dir
    current_keyword_baseline = _count_saved_pdf_files(key_save_dir)

    try:
        planned_engines = ctx.crawl_scheduler.plan_engines(ctx.crawler_engines, key)
        if not planned_engines:
            return True

        if task.get("status") in ("stopping", "stopped"):
            return True
        if not _check_group_quota_and_update_task(ctx, task):
            return True

        global_downloaded_now = int(task["progress"].get("task_total_papers_downloaded", 0) or 0)
        if ctx.crawl_group_id:
            group_snapshot = get_task_group_snapshot(ctx.crawl_group_id)
            group_remaining = max(0, int(group_snapshot["limit"] - group_snapshot["downloaded"])) if group_snapshot else 0
            remaining_for_task = min(ctx.effective_download_count - global_downloaded_now, group_remaining)
        else:
            remaining_for_task = ctx.effective_download_count - global_downloaded_now

        if remaining_for_task <= 0:
            return True

        active_count = max(1, len(planned_engines))
        per_engine_quota = max(1, (remaining_for_task + active_count - 1) // active_count)
        if active_count > 1:
            task["progress"]["current_status_msg"] = f"并发启动{active_count}个爬虫引擎处理关键词: {key}"
            futures = {}
            with ThreadPoolExecutor(max_workers=active_count, thread_name_prefix="crawl-engine") as engine_pool:
                for plan_item in planned_engines:
                    futures[engine_pool.submit(
                        _execute_single_engine,
                        plan_item.engine_name,
                        key,
                        key_save_dir,
                        ctx,
                        task,
                        plan_item,
                        per_engine_quota,
                        refresh_fn,
                    )] = plan_item.engine_name
                for future in as_completed(futures):
                    engine_name = futures[future]
                    try:
                        engine_final, success = future.result()
                        if engine_final <= 0:
                            task["progress"]["current_status_msg"] = f"[{engine_name}] 未下载到论文"
                    except EngineExecutionError as e:
                        task["progress"]["error_count"] = int(task["progress"].get("error_count", 0) or 0) + 1
                        _append_task_log(task, str(e))
                        _append_task_result(task, {"keyword": key, "engine": engine_name, "status": "failed", "error": str(e)})
                        task["progress"]["current_status_msg"] = f"[{engine_name}] 失败：{str(e)}"
                    except Exception as e:
                        task["progress"]["error_count"] = int(task["progress"].get("error_count", 0) or 0) + 1
                        _append_task_log(task, f"[{engine_name}] {str(e)}")
                        _append_task_result(task, {"keyword": key, "engine": engine_name, "status": "failed", "error": str(e)})
        else:
            plan_item = planned_engines[0]
            engine_name = plan_item.engine_name
            runtime_ip_address = str(plan_item.runtime.ip_address or "").strip()
            ip_hint = f" IP={runtime_ip_address}" if runtime_ip_address else ""
            task["progress"]["current_status_msg"] = (
                f"[{engine_name}] 正在检索关键词: {key} (已保存 {global_downloaded_now}/{ctx.effective_download_count}){ip_hint}"
            )
            try:
                engine_final, success = _execute_single_engine(
                    engine_name,
                    key,
                    key_save_dir,
                    ctx,
                    task,
                    plan_item,
                    remaining_for_task,
                    refresh_fn,
                )
                if engine_final <= 0:
                    task["progress"]["current_status_msg"] = f"[{engine_name}] 未下载到论文，切换下一个引擎..."
            except EngineExecutionError as e:
                task["progress"]["error_count"] = int(task["progress"].get("error_count", 0) or 0) + 1
                _append_task_log(task, str(e))
                _append_task_result(task, {"keyword": key, "engine": engine_name, "status": "failed", "error": str(e)})
                task["progress"]["current_status_msg"] = f"[{engine_name}] 失败：{str(e)}，切换下一个引擎..."

        if ctx.enable_data_cleaning and task.get("status") not in ("stopping", "stopped"):
            task["progress"]["current_status_msg"] = f"开始清洗: {key}"
            cleaning_stats = run_ai_cleaning(task, key, key_save_dir)
            _append_task_result(task, {"keyword": key, "status": "cleaned", "cleaning": cleaning_stats})
        refresh_fn(f"关键词完成: {key}", force=True)
    except Exception as e:
        task["progress"]["error_count"] = int(task["progress"].get("error_count", 0) or 0) + 1
        _append_task_log(task, f"Error processing {key}: {str(e)}")
        _append_task_result(task, {"keyword": key, "status": "failed", "error": str(e)})
    finally:
        task["current_engine"] = None

    return True


def _finalize_task(task: Dict[str, Any], ctx: CrawlTaskContext) -> None:
    task["progress"]["processed_keywords"] = len(ctx.keywords)
    failed_results = [
        item for item in task["results"]
        if isinstance(item, dict) and str(item.get("status", "")).lower() == "failed"
    ]
    task_downloaded_final = int(task["progress"].get("task_total_papers_downloaded", 0) or 0)

    if task.get("status") == "stopping":
        task["status"] = "stopped"
        if not str(task["progress"].get("current_status_msg", "")).strip():
            task["progress"]["current_status_msg"] = "任务已停止"
    elif failed_results and task_downloaded_final <= 0:
        task["status"] = "failed"
        first_error = str(failed_results[0].get("error", "")).strip() or "引擎执行失败"
        task["progress"]["current_status_msg"] = f"任务失败：{first_error}"
    elif task_downloaded_final <= 0:
        task["status"] = "failed"
        task["progress"]["current_status_msg"] = "任务失败：所有已选引擎均未抓取到论文，请更换关键词或检查网络"
    else:
        task["status"] = "completed"
        if ctx.enable_data_cleaning:
            task["progress"]["current_status_msg"] = (
                f"全部完成：保留{task['progress']['cleaning_kept']}篇，删除{task['progress']['cleaning_removed']}篇"
            )
        else:
            task["progress"]["current_status_msg"] = "All tasks completed."

    _mark_task_finished(task)


def run_crawl_task(task_id: str, req_data: Dict[str, Any]) -> None:
    task = _get_task_from_storage(task_id)
    if not task:
        return

    task["status"] = "running"
    task["updated_at"] = _now_ms()
    _set_task_to_storage(task_id, task)

    try:
        ctx = _initialize_task_context(task, req_data)
    except TaskValidationError as e:
        task["status"] = "failed"
        task["progress"]["current_status_msg"] = f"任务配置错误：{str(e)}"
        _append_task_log(task, f"Validation error: {str(e)}")
        _mark_task_finished(task)
        return
    except KeywordLoadError as e:
        task["status"] = "failed"
        task["progress"]["current_status_msg"] = f"关键词加载失败：{str(e)}"
        _append_task_log(task, f"Keyword load error: {str(e)}")
        _mark_task_finished(task)
        return

    last_scan_at = 0.0
    last_task_saved = 0
    current_keyword_scan_dir = ""
    current_keyword_baseline = 0

    def _apply_total_downloaded(saved_total: int) -> None:
        nonlocal last_task_saved
        normalized_saved = max(0, int(saved_total or 0))
        task["progress"]["task_total_papers_downloaded"] = normalized_saved
        if ctx.crawl_group_id:
            group_disk_downloaded = sync_group_disk_progress(ctx.crawl_group_id, ctx.output_dir)
            prev_total_downloaded = int(task["progress"].get("total_papers_downloaded", 0) or 0)
            target_total = min(ctx.effective_download_count, normalized_saved)
            delta = max(0, target_total - prev_total_downloaded)
            accepted, group_downloaded, reached = consume_group_quota(ctx.crawl_group_id, delta)
            task["progress"]["total_papers_downloaded"] = prev_total_downloaded + accepted
            task["progress"]["group_downloaded"] = group_downloaded
            task["progress"]["group_downloaded_disk"] = int(group_disk_downloaded)
            if reached:
                stop_task_group(ctx.crawl_group_id, "已达到多引擎并行任务总篇数上限，停止全部任务")
        else:
            task["progress"]["total_papers_downloaded"] = min(ctx.effective_download_count, normalized_saved)
            task["progress"]["group_downloaded_disk"] = normalized_saved

    def _refresh_download_progress(status_title: str = "", force: bool = False) -> int:
        nonlocal last_scan_at, last_task_saved, current_keyword_scan_dir, current_keyword_baseline
        now_ts = time.monotonic()
        scan_interval = crawl_config.DOWNLOAD_SCAN_INTERVAL_SECONDS
        if force or now_ts - last_scan_at >= scan_interval:
            current_total = _count_saved_pdf_files(ctx.output_dir)
            last_task_saved = max(0, current_total - ctx.task_download_baseline)
            last_scan_at = now_ts
        keyword_saved = 0
        if current_keyword_scan_dir:
            keyword_saved = max(0, _count_saved_pdf_files(current_keyword_scan_dir) - current_keyword_baseline)
        task["progress"]["current_paper_count"] = keyword_saved
        _apply_total_downloaded(last_task_saved)
        if status_title:
            task["progress"]["last_paper"] = status_title
            task["progress"]["current_status_msg"] = status_title
        return last_task_saved

    for idx, key in enumerate(ctx.keywords):
        if task.get("status") in ("stopping", "stopped"):
            break
        if not _check_group_quota_and_update_task(ctx, task):
            break
        if int(task["progress"].get("task_total_papers_downloaded", 0) or 0) >= ctx.effective_download_count:
            break

        current_keyword_scan_dir = os.path.join(ctx.output_dir, re.sub(r'[\\/*?:"<>|]', "_", key))
        current_keyword_baseline = _count_saved_pdf_files(current_keyword_scan_dir)
        _process_keyword(idx, key, ctx, task, _refresh_download_progress)
        _refresh_download_progress(f"关键词完成: {key}", force=True)

        current_keyword_scan_dir = ""
        current_keyword_baseline = 0

        if task.get("status") in ("stopping", "stopped"):
            break

    if task.get("status") == "stopping":
        task["status"] = "stopped"
        if not str(task["progress"].get("current_status_msg", "")).strip():
            task["progress"]["current_status_msg"] = "任务已停止"
        _mark_task_finished(task)
    elif task.get("status") != "stopped":
        _finalize_task(task, ctx)


def _reserve_executor_slot() -> Tuple[int, int]:
    global TASK_EXECUTOR_PENDING, TASK_EXECUTOR_ENQUEUE_SEQ
    with TASK_EXECUTOR_LOCK:
        if TASK_EXECUTOR_PENDING >= TASK_EXECUTOR_PENDING_LIMIT:
            return -1, 0
        TASK_EXECUTOR_PENDING += 1
        TASK_EXECUTOR_ENQUEUE_SEQ += 1
        return TASK_EXECUTOR_PENDING, TASK_EXECUTOR_ENQUEUE_SEQ


def _release_executor_slot():
    global TASK_EXECUTOR_PENDING
    with TASK_EXECUTOR_LOCK:
        TASK_EXECUTOR_PENDING = max(0, TASK_EXECUTOR_PENDING - 1)


def _inc_executor_running():
    global TASK_EXECUTOR_RUNNING, TASK_EXECUTOR_STARTED_SEQ
    with TASK_EXECUTOR_LOCK:
        TASK_EXECUTOR_RUNNING += 1
        TASK_EXECUTOR_STARTED_SEQ += 1
        return TASK_EXECUTOR_STARTED_SEQ


def _dec_executor_running():
    global TASK_EXECUTOR_RUNNING
    with TASK_EXECUTOR_LOCK:
        TASK_EXECUTOR_RUNNING = max(0, TASK_EXECUTOR_RUNNING - 1)


def _start_task_with_executor_slot(task_id: str, req_data: Dict[str, Any]):
    start_ts = time.time()
    try:
        started_seq = _inc_executor_running()
        task = _get_task_from_storage(task_id)
        if task:
            progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
            progress["queue_waiting"] = False
            progress["queue_started_seq"] = started_seq
            if str(progress.get("current_status_msg") or "").startswith("任务进入执行队列"):
                progress["current_status_msg"] = "任务线程已启动"
            task["progress"] = progress
            _set_task_to_storage(task_id, task)
        try:
            run_crawl_task(task_id, req_data)
        except Exception as exc:
            failed_task = _get_task_from_storage(task_id)
            if failed_task:
                failed_task["status"] = "failed"
                failed_progress = failed_task.get("progress") if isinstance(failed_task.get("progress"), dict) else {}
                failed_progress["current_status_msg"] = f"任务执行异常：{str(exc)}"
                failed_task["progress"] = failed_progress
                _append_task_log(failed_task, f"Executor error: {str(exc)}")
                _mark_task_finished(failed_task)
                _set_task_to_storage(task_id, failed_task)
        finally:
            post_task = _get_task_from_storage(task_id)
            if post_task and str(post_task.get("status") or "").lower() == "running":
                post_progress = post_task.get("progress") if isinstance(post_task.get("progress"), dict) else {}
                current_msg = str(post_progress.get("current_status_msg") or "")
                processed_keywords = int(post_progress.get("processed_keywords") or 0)
                if processed_keywords <= 0 and current_msg in {"任务线程已启动", "任务进入执行队列（排队深度 1）"}:
                    post_task["status"] = "failed"
                    post_progress["current_status_msg"] = "任务未进入爬取流程，请重试"
                    post_task["progress"] = post_progress
                    _append_task_log(post_task, "Task exited before crawl workflow started")
                    _mark_task_finished(post_task)
                    _set_task_to_storage(task_id, post_task)
    finally:
        _record_task_runtime_seconds(time.time() - start_ts)
        _dec_executor_running()
        _release_executor_slot()


def _resolve_extractor_id(req_data: Dict[str, Any]) -> str:
    direct_id = str(req_data.get("extractor_id", "")).strip()
    if direct_id:
        return direct_id
    profile = req_data.get("extractor_profile")
    if isinstance(profile, dict):
        nested_id = str(profile.get("id", "")).strip()
        if nested_id:
            return nested_id
    return ""


def _find_active_task_by_extractor(extractor_id: str, allow_parallel: bool = False, parallel_slot_key: str = "") -> Optional[str]:
    if not extractor_id:
        return None
    tasks_map = _iter_tasks_from_storage()
    normalized_slot_key = str(parallel_slot_key or "").strip()
    for task_id, task in tasks_map.items():
        status = str(task.get("status") or "").strip().lower()
        if status in FINAL_TASK_STATES:
            continue
        progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
        active_extractor_id = str(progress.get("extractor_id") or "").strip()
        if active_extractor_id and active_extractor_id == extractor_id:
            if allow_parallel:
                active_slot_key = str(progress.get("parallel_slot_key") or "").strip()
                if normalized_slot_key:
                    if active_slot_key == normalized_slot_key:
                        return task_id
                    continue
                continue
            return task_id
    return None


def start_crawl_task(task_id: str, req_data: Dict[str, Any]) -> Tuple[bool, str, Optional[str]]:
    cleanup_finished_tasks()
    cleanup_finished_task_groups()
    extractor_id = _resolve_extractor_id(req_data)
    parallel_slot_key = str(req_data.get("parallel_slot_key", "")).strip()
    create_task(task_id)
    if extractor_id:
        task = _get_task_from_storage(task_id)
        if task:
            progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
            progress["extractor_id"] = extractor_id
            if parallel_slot_key:
                progress["parallel_slot_key"] = parallel_slot_key
            task["progress"] = progress
            _set_task_to_storage(task_id, task)
    pending_depth, queue_seq = _reserve_executor_slot()
    if pending_depth < 0:
        task = _get_task_from_storage(task_id)
        if task:
            progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
            task["status"] = "failed"
            progress["current_status_msg"] = "系统繁忙：任务排队已满，请稍后重试"
            progress["queue_waiting"] = False
            task["progress"] = progress
            _mark_task_finished(task)
            _set_task_to_storage(task_id, task)
        return False, "系统繁忙：任务排队已满", None
    task = _get_task_from_storage(task_id)
    if task:
        progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
        progress["queue_waiting"] = True
        progress["queue_depth"] = pending_depth
        progress["queue_seq"] = queue_seq
        progress["executor_workers"] = TASK_EXECUTOR_MAX_WORKERS
        progress["queue_limit"] = TASK_EXECUTOR_PENDING_LIMIT
        progress["current_status_msg"] = f"任务进入执行队列（排队深度 {pending_depth}）"
        task["progress"] = progress
        _set_task_to_storage(task_id, task)
    try:
        TASK_EXECUTOR.submit(_start_task_with_executor_slot, task_id, req_data)
    except Exception as e:
        _release_executor_slot()
        task = _get_task_from_storage(task_id)
        if task:
            progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
            task["status"] = "failed"
            progress["queue_waiting"] = False
            progress["current_status_msg"] = f"任务提交失败: {str(e)}"
            task["progress"] = progress
            _mark_task_finished(task)
            _set_task_to_storage(task_id, task)
        return False, f"任务提交失败: {str(e)}", None
    return True, "任务已进入执行队列", task_id
