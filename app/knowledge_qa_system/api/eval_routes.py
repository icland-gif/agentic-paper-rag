import json
import os
import uuid

from flask import Blueprint, current_app, jsonify, render_template, request

from ..evaluation.runner import (
    run_evaluation,
    get_evaluation_progress,
    get_evaluation_report,
    list_evaluations,
)
from ..utils.local_rag_client import get_chat_runtime_config

eval_bp = Blueprint("eval_bp", __name__)


class ApiError(Exception):
    def __init__(self, message: str, status_code: int = 400, code: str = "BAD_REQUEST"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def _api_ok(data=None):
    return jsonify({"status": "success", "data": data})


@eval_bp.route("/evaluation", methods=["GET"])
def eval_page():
    """Render the evaluation page."""
    return render_template(
        "evaluation.html",
        chat_runtime_config=get_chat_runtime_config(),
    )


@eval_bp.route("/api/evaluation/run", methods=["POST"])
def run_eval_api():
    """Start a batch evaluation."""
    data = request.get_json(silent=True) or {}
    chat_id = data.get("chat_id")
    test_questions = data.get("test_questions") or []
    model_override = data.get("model") or None

    if not chat_id:
        return jsonify({"status": "error", "code": "INVALID_PARAM", "message": "请选择对话"}), 400
    if not test_questions or not isinstance(test_questions, list):
        return jsonify({"status": "error", "code": "INVALID_PARAM", "message": "请提供测试问题"}), 400

    # Validate questions
    valid = []
    for item in test_questions:
        if isinstance(item, str):
            item = {"question": item}
        if isinstance(item, dict) and item.get("question"):
            valid.append(item)
    if not valid:
        return jsonify({"status": "error", "code": "INVALID_PARAM", "message": "没有有效问题"}), 400

    eval_id = run_evaluation(chat_id, valid, model_override)
    return _api_ok({"eval_id": eval_id, "message": "评测任务已提交"})


@eval_bp.route("/api/evaluation/<eval_id>/progress", methods=["GET"])
def eval_progress_api(eval_id):
    """Poll evaluation progress."""
    progress = get_evaluation_progress(eval_id)
    if not progress:
        return jsonify({"status": "error", "message": "任务不存在"}), 404
    return _api_ok(progress)


@eval_bp.route("/api/evaluation/<eval_id>/report", methods=["GET"])
def eval_report_api(eval_id):
    """Fetch completed evaluation report."""
    report = get_evaluation_report(eval_id)
    if not report:
        return jsonify({"status": "error", "message": "报告不存在或未完成"}), 404
    return _api_ok(report)


@eval_bp.route("/api/evaluation/upload", methods=["POST"])
def eval_upload_api():
    """Upload a JSON file of test questions."""
    if "file" not in request.files:
        return jsonify({"status": "error", "message": "请选择文件"}), 400

    file = request.files["file"]
    if not file.filename or not file.filename.endswith(".json"):
        return jsonify({"status": "error", "message": "请上传 JSON 文件"}), 400

    try:
        content = file.read().decode("utf-8")
        questions = json.loads(content)
    except Exception as e:
        return jsonify({"status": "error", "message": f"JSON 解析失败: {e}"}), 400

    if not isinstance(questions, list):
        return jsonify({"status": "error", "message": "JSON 格式应为数组"}), 400

    return _api_ok({"questions": questions, "count": len(questions)})


@eval_bp.route("/api/evaluation/list", methods=["GET"])
def eval_list_api():
    """List saved evaluation reports."""
    reports = list_evaluations()
    return _api_ok(reports)
