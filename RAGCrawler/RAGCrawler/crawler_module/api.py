import json
import os
import time
import uuid
from threading import Lock
try:
    import tkinter as tk
    from tkinter import filedialog
except Exception:
    tk = None
    filedialog = None

from flask import Blueprint, Response, current_app, jsonify, make_response, render_template, request, stream_with_context

try:
    from .spider_generator import SpiderCodeGenerator, analyze_and_generate, save_and_register, test_crawl
except ImportError:
    pass

try:
    from .service import (
        build_task_snapshot,
        cleanup_finished_task_groups,
        cleanup_finished_tasks,
        get_default_crawled_dir,
        normalize_request_data,
        start_crawl_task,
        stop_task,
        pause_task,
        resume_task,
    )
except ImportError:
    import sys
    package_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    if package_root not in sys.path:
        sys.path.insert(0, package_root)
    from crawler_module.service import (
        build_task_snapshot,
        cleanup_finished_task_groups,
        cleanup_finished_tasks,
        get_default_crawled_dir,
        normalize_request_data,
        start_crawl_task,
        stop_task,
        pause_task,
        resume_task,
    )


crawl = Blueprint("crawl", __name__)
EXTRACTOR_STORE_LOCK = Lock()


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "on"}


def _normalize_dict(value):
    return value if isinstance(value, dict) else {}


def _get_extractor_store_path():
    app_root = getattr(current_app, "root_path", "") or ""
    if app_root:
        return os.path.join(app_root, "data", "extractors", "records.json")
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "extractors", "records.json"))


def _ensure_extractor_store():
    store_path = _get_extractor_store_path()
    os.makedirs(os.path.dirname(store_path), exist_ok=True)
    if not os.path.exists(store_path):
        with open(store_path, "w", encoding="utf-8") as f:
            json.dump([], f, ensure_ascii=False)


def _read_extractors():
    _ensure_extractor_store()
    store_path = _get_extractor_store_path()
    try:
        with open(store_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _write_extractors(items):
    _ensure_extractor_store()
    store_path = _get_extractor_store_path()
    with open(store_path, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


@crawl.route("/select_folder", methods=["GET"])
def select_folder_api():
    default_path = get_default_crawled_dir()
    headless = (os.name != "nt" and not os.environ.get("DISPLAY")) or str(os.environ.get("RAGCRAWLER_HEADLESS", "")).strip().lower() in ["1", "true", "yes", "on"]
    if headless or tk is None or filedialog is None:
        return jsonify(
            {
                "ok": False,
                "headless": True,
                "path": default_path,
                "message": "当前环境不支持图形化目录选择，请手动输入下载目录",
            }
        )
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        folder_path = filedialog.askdirectory(title="请选择下载目录")
        root.destroy()
        if folder_path:
            return jsonify({"ok": True, "path": os.path.abspath(folder_path)})
        return jsonify({"ok": False, "path": default_path, "message": "未选择文件夹"})
    except Exception as e:
        return jsonify({"ok": False, "path": default_path, "headless": True, "message": f"目录选择不可用: {str(e)}"})


@crawl.route("/crawl/default-output-dir", methods=["GET"])
def crawl_default_output_dir():
    return jsonify({"ok": True, "path": get_default_crawled_dir()})


@crawl.route("/crawl", methods=["GET", "POST"])
@crawl.route("/crawl-v2", methods=["GET", "POST"])
def crawl_papers():
    if request.method == "GET":
        resp = make_response(render_template("crawl.html"))
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp
    req_data = request.form.to_dict(flat=False) if request.form else (request.get_json(silent=True) or {})
    req_data = normalize_request_data(req_data)
    task_id = str(uuid.uuid4())
    ok, message, related_task_id = start_crawl_task(task_id, req_data)
    if not ok:
        if related_task_id:
            return jsonify(
                {
                    "ok": False,
                    "code": 409,
                    "status": "duplicate",
                    "task_id": related_task_id,
                    "existing_task_id": related_task_id,
                    "message": message,
                }
            ), 409
        return jsonify({"ok": False, "code": 429, "status": "rejected", "task_id": task_id, "message": message}), 429
    return jsonify({"ok": True, "code": 200, "status": "started", "task_id": related_task_id or task_id, "message": message})


@crawl.route("/crawl/status/<task_id>")
def crawl_status(task_id):
    def generate():
        loop_count = 0
        while True:
            if loop_count % 20 == 0:
                cleanup_finished_tasks()
            if loop_count % 40 == 0:
                cleanup_finished_task_groups()
            task_data = build_task_snapshot(task_id)
            if task_data is None:
                yield f"data: {json.dumps({'status': 'unknown', 'message': 'Task not found'})}\n\n"
                break
            yield f"data: {json.dumps(task_data)}\n\n"
            if task_data["status"] in ["completed", "failed", "stopped"]:
                break
            time.sleep(1.0)
            loop_count += 1

    resp = Response(stream_with_context(generate()), mimetype="text/event-stream")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@crawl.route("/crawl/task/<task_id>", methods=["GET"])
def crawl_task_snapshot(task_id):
    cleanup_finished_tasks()
    cleanup_finished_task_groups()
    task_data = build_task_snapshot(task_id)
    if task_data is None:
        return jsonify({"ok": False, "message": "Task not found"}), 404
    return jsonify({"ok": True, "data": task_data})


@crawl.route("/crawl/stop/<task_id>", methods=["POST"])
def stop_crawl(task_id):
    ok, message = stop_task(task_id)
    return jsonify({"ok": ok, "message": message})


@crawl.route("/crawl/pause/<task_id>", methods=["POST"])
def pause_crawl(task_id):
    ok, message = pause_task(task_id)
    return jsonify({"ok": ok, "message": message})


@crawl.route("/crawl/resume/<task_id>", methods=["POST"])
def resume_crawl(task_id):
    ok, message = resume_task(task_id)
    return jsonify({"ok": ok, "message": message})


@crawl.route("/crawl/extractors", methods=["GET"])
@crawl.route("/crawl-v2/extractors", methods=["GET"])
@crawl.route("/extractors", methods=["GET"])
def list_extractors():
    try:
        with EXTRACTOR_STORE_LOCK:
            items = _read_extractors()
        return jsonify({"ok": True, "data": items})
    except Exception as e:
        return jsonify({"ok": False, "msg": f"读取提取器失败: {e}"}), 500


@crawl.route("/crawl/extractors/upsert", methods=["POST"])
@crawl.route("/crawl-v2/extractors/upsert", methods=["POST"])
@crawl.route("/extractors/upsert", methods=["POST"])
def upsert_extractor():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "msg": "参数错误"}), 400
    extractor_id = str(payload.get("id") or "").strip()
    name = str(payload.get("name") or "").strip()
    domain = str(payload.get("domain") or "").strip()
    keywords = payload.get("keywords") if isinstance(payload.get("keywords"), list) else []
    engines = payload.get("engines") if isinstance(payload.get("engines"), list) else []
    download_count = int(payload.get("download_count") or 100)
    output_dir = str(payload.get("output_dir") or "").strip()
    crawl_options = _normalize_dict(payload.get("crawl_options"))
    use_proxy_pool = _parse_bool(payload.get("use_proxy_pool")) or _parse_bool(crawl_options.get("use_proxy_pool"))
    enable_data_cleaning = _parse_bool(payload.get("enable_data_cleaning")) or _parse_bool(crawl_options.get("enable_data_cleaning"))
    ui_context = _normalize_dict(payload.get("ui_context"))
    extractor_schema_version = int(payload.get("extractor_schema_version") or 2)
    clean_keywords = [str(k).strip() for k in keywords if str(k).strip()]
    clean_engines = [str(e).strip() for e in engines if str(e).strip()]
    if not extractor_id or not name or not domain or not clean_keywords or not clean_engines:
        return jsonify({"ok": False, "msg": "参数不完整"}), 400
    normalized = {
        "id": extractor_id,
        "name": name,
        "domain": domain,
        "keywords": clean_keywords,
        "engines": clean_engines,
        "download_count": max(1, download_count),
        "output_dir": output_dir,
        "use_proxy_pool": use_proxy_pool,
        "enable_data_cleaning": enable_data_cleaning,
        "extractor_schema_version": max(1, extractor_schema_version),
        "crawl_options": {
            "use_proxy_pool": use_proxy_pool,
            "enable_data_cleaning": enable_data_cleaning,
        },
        "ui_context": ui_context,
    }
    try:
        with EXTRACTOR_STORE_LOCK:
            items = _read_extractors()
            idx = next((i for i, item in enumerate(items) if str(item.get("id", "")) == extractor_id), -1)
            if idx >= 0:
                items[idx] = normalized
            else:
                items.insert(0, normalized)
            _write_extractors(items)
    except Exception as e:
        return jsonify({"ok": False, "msg": f"写入提取器失败: {e}"}), 500
    return jsonify({"ok": True, "data": normalized})


@crawl.route("/crawl/extractors/delete", methods=["POST"])
@crawl.route("/crawl-v2/extractors/delete", methods=["POST"])
@crawl.route("/extractors/delete", methods=["POST"])
def delete_extractor():
    payload = request.get_json(silent=True) or {}
    extractor_id = str(payload.get("id") or "").strip()
    if not extractor_id:
        return jsonify({"ok": False, "msg": "参数错误"}), 400
    try:
        with EXTRACTOR_STORE_LOCK:
            items = _read_extractors()
            next_items = [item for item in items if str(item.get("id", "")) != extractor_id]
            if len(next_items) == len(items):
                return jsonify({"ok": False, "msg": "记录不存在"}), 404
            _write_extractors(next_items)
    except Exception as e:
        return jsonify({"ok": False, "msg": f"删除提取器失败: {e}"}), 500
    return jsonify({"ok": True})


@crawl.route("/spider-generator/analyze", methods=["POST"])
def analyze_site():
    payload = request.get_json(silent=True) or {}
    site_url = str(payload.get("url") or "").strip()
    if not site_url:
        return jsonify({"ok": False, "message": "请提供网站URL"}), 400
    if not site_url.startswith(("http://", "https://")):
        site_url = "https://" + site_url
    try:
        generator = SpiderCodeGenerator()
        analysis = generator.analyze_site(site_url)
        if analysis.get("error"):
            return jsonify({"ok": False, "message": analysis["error"]}), 400
        return jsonify({
            "ok": True,
            "data": {
                "host": analysis.get("host", ""),
                "site_name": analysis.get("site_name", ""),
                "site_type": analysis.get("site_type", "generic"),
                "suggested_name": analysis.get("suggested_name", ""),
                "search_url_pattern": analysis.get("search_url_pattern", ""),
                "detected_features": analysis.get("detected_features", []),
                "uses_api": analysis.get("uses_api", False),
                "api_endpoint": analysis.get("api_endpoint", ""),
                "requires_javascript": analysis.get("requires_javascript", False),
                "sample_article_links": analysis.get("structure", {}).get("sample_article_links", [])[:5],
                "structure": analysis.get("structure", {}),
                "anti_scraping": analysis.get("anti_scraping", {}),
            }
        })
    except Exception as e:
        return jsonify({"ok": False, "message": f"分析失败: {str(e)}"}), 500


@crawl.route("/spider-generator/generate", methods=["POST"])
def generate_spider():
    payload = request.get_json(silent=True) or {}
    site_url = str(payload.get("url") or "").strip()
    engine_name = str(payload.get("engine_name") or "").strip()
    if not site_url:
        return jsonify({"ok": False, "message": "请提供网站URL"}), 400
    if not site_url.startswith(("http://", "https://")):
        site_url = "https://" + site_url
    try:
        result = analyze_and_generate(site_url, engine_name or None)
        if not result.get("ok"):
            return jsonify({"ok": False, "message": result.get("error", "生成失败")}), 400
        return jsonify({
            "ok": True,
            "data": {
                "generated_code": result.get("generated_code", ""),
                "suggested_name": result.get("suggested_name", ""),
                "analysis": result.get("analysis", {}),
            }
        })
    except Exception as e:
        return jsonify({"ok": False, "message": f"生成失败: {str(e)}"}), 500


@crawl.route("/spider-generator/preview", methods=["POST"])
def preview_spider():
    payload = request.get_json(silent=True) or {}
    site_url = str(payload.get("url") or "").strip()
    engine_name = str(payload.get("engine_name") or "").strip()
    if not site_url:
        return jsonify({"ok": False, "message": "请提供网站URL"}), 400
    if not site_url.startswith(("http://", "https://")):
        site_url = "https://" + site_url
    try:
        generator = SpiderCodeGenerator()
        analysis = generator.analyze_site(site_url)
        if analysis.get("error"):
            return jsonify({"ok": False, "message": analysis["error"]}), 400
        code = generator.generate_engine_code(analysis, engine_name or None)
        return jsonify({
            "ok": True,
            "data": {
                "code": code,
                "analysis_summary": {
                    "host": analysis.get("host", ""),
                    "site_name": analysis.get("site_name", ""),
                    "suggested_name": analysis.get("suggested_name", ""),
                    "detected_features": analysis.get("detected_features", []),
                }
            }
        })
    except Exception as e:
        return jsonify({"ok": False, "message": f"预览失败: {str(e)}"}), 500


@crawl.route("/spider-generator/save", methods=["POST"])
def save_spider():
    payload = request.get_json(silent=True) or {}
    code = str(payload.get("code") or "").strip()
    engine_name = str(payload.get("engine_name") or "").strip()
    auto_register = payload.get("auto_register", True)
    if not code:
        return jsonify({"ok": False, "message": "请提供生成的代码"}), 400
    if not engine_name:
        return jsonify({"ok": False, "message": "请提供引擎名称"}), 400
    if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", engine_name):
        return jsonify({"ok": False, "message": "引擎名称只能包含字母、数字和下划线"}), 400
    try:
        generator = SpiderCodeGenerator()
        spiders_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "crawler_module", "spiders", "generated")
        os.makedirs(spiders_dir, exist_ok=True)
        safe_name = re.sub(r"[^a-zA-Z0-9_]", "_", engine_name)
        filename = f"{safe_name}.py"
        filepath = os.path.join(spiders_dir, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(code)
        result = {"ok": True, "saved_path": filepath, "message": f"已保存到 {filepath}"}
        if auto_register:
            try:
                import importlib
                module_name = f"crawler_module.spiders.generated.{safe_name}"
                module = importlib.import_module(module_name)
                engine_class_name = safe_name.title().replace("_", "")
                engine_class = getattr(module, f"{engine_class_name}Engine")
                from crawler_module.engines import engine_registry
                engine_registry.register(safe_name, lambda cls=engine_class: cls())
                result["registered"] = True
                result["message"] = f"引擎已保存并注册为: {safe_name}"
            except Exception as reg_err:
                result["registered"] = False
                result["message"] = f"已保存但注册失败: {str(reg_err)}"
        return jsonify(result)
    except Exception as e:
        return jsonify({"ok": False, "message": f"保存失败: {str(e)}"}), 500


@crawl.route("/spider-generator/engines", methods=["GET"])
def list_generated_engines():
    try:
        from crawler_module.engines import engine_registry
        all_engines = engine_registry.names()
        generated_engines = []
        spiders_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "crawler_module", "spiders", "generated")
        if os.path.exists(spiders_dir):
            for filename in os.listdir(spiders_dir):
                if filename.endswith(".py") and not filename.startswith("_"):
                    engine_name = filename[:-3]
                    generated_engines.append({
                        "name": engine_name,
                        "file": filename,
                        "registered": engine_name in all_engines,
                        "path": os.path.join(spiders_dir, filename),
                    })
        return jsonify({
            "ok": True,
            "data": {
                "all_engines": all_engines,
                "generated_engines": generated_engines,
            }
        })
    except Exception as e:
        return jsonify({"ok": False, "message": f"获取引擎列表失败: {str(e)}"}), 500


@crawl.route("/spider-generator/delete", methods=["POST"])
def delete_generated_engine():
    payload = request.get_json(silent=True) or {}
    engine_name = str(payload.get("engine_name") or "").strip()
    if not engine_name:
        return jsonify({"ok": False, "message": "请提供引擎名称"}), 400
    try:
        safe_name = re.sub(r"[^a-zA-Z0-9_]", "_", engine_name)
        spiders_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "crawler_module", "spiders", "generated")
        filepath = os.path.join(spiders_dir, f"{safe_name}.py")
        if os.path.exists(filepath):
            os.remove(filepath)
            try:
                from crawler_module.engines import engine_registry
                if safe_name in engine_registry.names():
                    del engine_registry._factories[safe_name]
            except Exception:
                pass
            return jsonify({"ok": True, "message": f"已删除引擎: {safe_name}"})
        return jsonify({"ok": False, "message": "引擎文件不存在"}), 404
    except Exception as e:
        return jsonify({"ok": False, "message": f"删除失败: {str(e)}"}), 500


@crawl.route("/spider-generator/test-crawl", methods=["POST"])
def test_spider_crawl():
    payload = request.get_json(silent=True) or {}
    engine_name = str(payload.get("engine_name") or "").strip()
    keyword = str(payload.get("keyword") or "").strip()
    max_results = max(1, min(20, int(payload.get("max_results") or 5)))
    if not engine_name:
        return jsonify({"ok": False, "message": "请提供引擎名称"}), 400
    if not keyword:
        return jsonify({"ok": False, "message": "请提供测试关键词"}), 400
    try:
        result = test_crawl(engine_name, keyword, max_results)
        if not result.get("ok"):
            return jsonify({"ok": False, "message": result.get("error", "测试抓取失败")}), 400
        crawl_result = result.get("result", {})
        crawl_results = crawl_result.get("results", [])
        return jsonify({
            "ok": True,
            "data": {
                "keyword": keyword,
                "engine": engine_name,
                "status": crawl_result.get("status", "unknown"),
                "count": crawl_result.get("count", 0),
                "downloaded": crawl_result.get("downloaded", 0),
                "details": {
                    "results": crawl_results,
                    "total": len(crawl_results),
                    "success_count": sum(1 for r in crawl_results if isinstance(r, dict) and r.get("status") == "success"),
                    "failed_count": sum(1 for r in crawl_results if isinstance(r, dict) and r.get("status") == "failed"),
                },
            }
        })
    except Exception as e:
        return jsonify({"ok": False, "message": f"测试抓取失败: {str(e)}"}), 500
