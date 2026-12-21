"""
Evaluation orchestrator.
Manages evaluation tasks — runs RAG queries and computes Ragas metrics.
"""
import concurrent.futures
import datetime
import json
import os
import threading
import time
import uuid
from typing import Dict, List, Optional

from .rag_hook import query_rag_for_eval
from .metrics import compute_metrics

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_REPORTS_DIR = os.path.join(BASE_DIR, "data", "evaluation_reports")
_EVAL_TASKS: Dict[str, dict] = {}
_EVAL_LOCK = threading.Lock()

os.makedirs(EVAL_REPORTS_DIR, exist_ok=True)

# ── Parallel RAG concurrency ──────────────────────────────────────────
_EVAL_MAX_WORKERS = int(os.environ.get("EVAL_MAX_WORKERS", "3"))


def _now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _report_path(eval_id: str) -> str:
    return os.path.join(EVAL_REPORTS_DIR, f"{eval_id}.json")


def run_evaluation(
    chat_id: str,
    test_questions: List[Dict],
    model_override: Optional[str] = None,
) -> str:
    """
    Start an evaluation task in a background thread.

    Args:
        chat_id: the chat/knowledge-base configuration to evaluate
        test_questions: list of {"question": str, "ground_truth": Optional[str]}
        model_override: optional LLM model for evaluation

    Returns:
        eval_id (str): unique ID for polling progress and fetching report
    """
    eval_id = uuid.uuid4().hex[:12]
    task = {
        "eval_id": eval_id,
        "chat_id": chat_id,
        "state": "pending",
        "progress": {"completed": 0, "total": len(test_questions)},
        "message": "Queued",
        "report": None,
        "created_at": _now_str(),
    }

    with _EVAL_LOCK:
        _EVAL_TASKS[eval_id] = task

    worker = threading.Thread(
        target=_run_eval_worker,
        args=(eval_id, chat_id, test_questions, model_override),
        daemon=True,
    )
    worker.start()

    return eval_id


def _run_eval_worker(
    eval_id: str,
    chat_id: str,
    test_questions: List[Dict],
    model_override: Optional[str],
):
    """Background worker: query RAG for each question in parallel, then compute metrics."""
    try:
        with _EVAL_LOCK:
            _EVAL_TASKS[eval_id]["state"] = "running"
            _EVAL_TASKS[eval_id]["message"] = "Running RAG queries..."

        total = len(test_questions)

        # Build work items (preserve original index for ordering)
        work_items = []
        for idx, item in enumerate(test_questions):
            question = str(item.get("question") or "").strip()
            ground_truth = str(item.get("ground_truth") or "").strip() or None
            if question:
                work_items.append((idx, question, ground_truth))

        samples_by_idx: Dict[int, dict] = {}
        completed = 0
        workers = min(_EVAL_MAX_WORKERS, max(1, len(work_items)))

        def _run_one(question: str, ground_truth: str | None) -> dict:
            """Run a single RAG query and return a sample dict."""
            try:
                rag_result = query_rag_for_eval(chat_id, question)
            except Exception as e:
                rag_result = {
                    "question": question,
                    "answer": f"[ERROR] {e}",
                    "contexts": [],
                    "reference_docs": [],
                    "retrieval_ms": 0,
                    "llm_ms": 0,
                }
            sample = {
                "question": rag_result["question"],
                "answer": rag_result["answer"],
                "contexts": rag_result["contexts"],
                "reference_docs": rag_result.get("reference_docs", []),
                "retrieval_ms": rag_result.get("retrieval_ms"),
                "llm_ms": rag_result.get("llm_ms"),
            }
            if ground_truth:
                sample["ground_truth"] = ground_truth
            return sample

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {}
            for idx, question, ground_truth in work_items:
                future = pool.submit(_run_one, question, ground_truth)
                future_map[future] = idx

            for future in concurrent.futures.as_completed(future_map):
                idx = future_map[future]
                try:
                    sample = future.result()
                except Exception as e:
                    sample = {
                        "question": work_items[0][1] if idx == 0 else "",
                        "answer": f"[FATAL] {e}",
                        "contexts": [],
                        "reference_docs": [],
                    }
                samples_by_idx[idx] = sample
                completed += 1
                with _EVAL_LOCK:
                    _EVAL_TASKS[eval_id]["progress"] = {
                        "completed": completed,
                        "total": total,
                    }
                    _EVAL_TASKS[eval_id]["message"] = (
                        f"RAG query {completed}/{total} complete ({workers} parallel)"
                    )

        # Reassemble in original order
        samples = [samples_by_idx[i] for i in sorted(samples_by_idx)]

        # Compute Ragas metrics
        with _EVAL_LOCK:
            _EVAL_TASKS[eval_id]["message"] = "Computing Ragas metrics..."

        metrics_result = compute_metrics(samples, model_override)

        # Build full report
        report = {
            "eval_id": eval_id,
            "chat_id": chat_id,
            "metrics_summary": metrics_result["metrics_summary"],
            "per_question": metrics_result["per_question"],
            "eval_model": metrics_result["eval_model"],
            "total_questions": len(samples),
            "timestamp": _now_str(),
        }

        # Save report to disk
        try:
            with open(_report_path(eval_id), "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

        with _EVAL_LOCK:
            _EVAL_TASKS[eval_id]["state"] = "completed"
            _EVAL_TASKS[eval_id]["message"] = "Evaluation complete"
            _EVAL_TASKS[eval_id]["report"] = report

    except Exception as e:
        with _EVAL_LOCK:
            _EVAL_TASKS[eval_id]["state"] = "failed"
            _EVAL_TASKS[eval_id]["message"] = str(e)


def get_evaluation_progress(eval_id: str) -> Optional[dict]:
    """Poll evaluation task progress."""
    with _EVAL_LOCK:
        task = _EVAL_TASKS.get(eval_id)
        if not task:
            return None
        return {
            "eval_id": task["eval_id"],
            "state": task["state"],
            "progress": task["progress"],
            "message": task["message"],
            "created_at": task["created_at"],
        }


def get_evaluation_report(eval_id: str) -> Optional[dict]:
    """Fetch a completed evaluation report."""
    # Try in-memory first
    with _EVAL_LOCK:
        task = _EVAL_TASKS.get(eval_id)
        if task and task.get("report"):
            return task["report"]

    # Fall back to disk
    path = _report_path(eval_id)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    return None


def list_evaluations() -> List[dict]:
    """List all evaluation reports (from disk)."""
    results = []
    if not os.path.exists(EVAL_REPORTS_DIR):
        return results
    for filename in sorted(os.listdir(EVAL_REPORTS_DIR), reverse=True):
        if not filename.endswith(".json"):
            continue
        path = os.path.join(EVAL_REPORTS_DIR, filename)
        try:
            with open(path, "r", encoding="utf-8") as f:
                report = json.load(f)
            results.append(
                {
                    "eval_id": report.get("eval_id"),
                    "chat_id": report.get("chat_id"),
                    "timestamp": report.get("timestamp"),
                    "metrics_summary": report.get("metrics_summary", {}),
                    "total_questions": report.get("total_questions", 0),
                }
            )
        except Exception:
            pass
    return results
