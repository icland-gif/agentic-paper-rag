from logging.handlers import RotatingFileHandler
import os
import json
import logging
import gzip
from flask import Flask, render_template, request, url_for
from .config import init_app as init_config

def create_app():
    app = Flask(__name__)
    # 加载统一配置
    init_config(app)
    app.config['TEMPLATES_AUTO_RELOAD'] = True
    app.jinja_env.auto_reload = True
    # 上传文件大小限制: 512MB
    app.config['MAX_CONTENT_LENGTH'] = 512 * 1024 * 1024
    app.config['ASSETS_MINIFIED'] = os.getenv('FLASK_ENV') == 'production'
    
    # 确保 PostgreSQL 表存在
    from .pg_pool import ensure_pg_tables
    with app.app_context():
        ensure_pg_tables()

    # 注册蓝图
    from .api.account import ac, init_login_manager
    from .api.keyword_generation import gen
    from .api.keywords_manage import kman
    from .api.index import main
    from .api.register import register
    from crawler_module.api import crawl
    from .api.system import system
    from .api.chat_routes import chat_bp
    from .api.statistics import statistics_bp
    from .api.task_api import task_bp
    from .api.eval_routes import eval_bp

    app.register_blueprint(register)
    app.register_blueprint(ac)
    app.register_blueprint(gen)
    app.register_blueprint(kman)
    app.register_blueprint(main)
    app.register_blueprint(crawl)
    app.register_blueprint(system)
    app.register_blueprint(chat_bp)
    app.register_blueprint(statistics_bp)
    app.register_blueprint(task_bp)
    app.register_blueprint(eval_bp)
    init_login_manager(app)
    
    # 配置日志
    try:
        logs_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
        if not os.path.exists(logs_dir):
            os.makedirs(logs_dir)

        file_handler = RotatingFileHandler(
            os.path.join(logs_dir, 'app.log'),
            maxBytes=10 * 1024 * 1024,  # 10 MB per file
            backupCount=10,             # keep up to 10 rotated files
            encoding='utf-8',
        )
        formatter = logging.Formatter(
            '%(asctime)s [%(levelname)s] %(name)s %(filename)s:%(lineno)d: %(message)s'
        )
        file_handler.setFormatter(formatter)
        file_handler.setLevel(logging.INFO)
        app.logger.addHandler(file_handler)
        app.logger.setLevel(logging.INFO)

        # Also log to stderr as fallback so tracebacks aren't silently lost
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        console_handler.setLevel(logging.WARNING)
        app.logger.addHandler(console_handler)
    except Exception as e:
        # 若日志初始化失败，不影响应用启动
        print('日志初始化失败:', e)

    @app.after_request
    def apply_gzip_compression(response):
        try:
            if response.status_code != 200 or response.direct_passthrough:
                return response
            if response.headers.get('Content-Encoding'):
                return response
            accept_encoding = (request.headers.get('Accept-Encoding') or '').lower()
            if 'gzip' not in accept_encoding:
                return response
            content_type = (response.mimetype or '').lower()
            compressible_types = {
                'text/html',
                'text/css',
                'application/javascript',
                'text/javascript',
                'application/json',
                'application/xml',
                'text/plain',
                'image/svg+xml'
            }
            if content_type not in compressible_types:
                return response
            data = response.get_data()
            if not data or len(data) < 1024:
                return response
            compressed = gzip.compress(data, compresslevel=6)
            if len(compressed) >= len(data):
                return response
            response.set_data(compressed)
            response.headers['Content-Encoding'] = 'gzip'
            response.headers['Content-Length'] = str(len(compressed))
            vary = response.headers.get('Vary')
            if vary:
                if 'Accept-Encoding' not in vary:
                    response.headers['Vary'] = f'{vary}, Accept-Encoding'
            else:
                response.headers['Vary'] = 'Accept-Encoding'
            return response
        except Exception:
            return response
    
    # Vite manifest helper for production asset loading
    _vite_manifest_cache = None

    def _load_manifest():
        nonlocal _vite_manifest_cache
        if _vite_manifest_cache is not None:
            return _vite_manifest_cache
        manifest_path = os.path.join(app.root_path, 'static', 'dist', '.vite', 'manifest.json')
        try:
            with open(manifest_path, 'r', encoding='utf-8') as f:
                _vite_manifest_cache = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            _vite_manifest_cache = {}
        return _vite_manifest_cache

    @app.context_processor
    def asset_processor():
        def asset(path):
            """Return the correct asset URL (dev: source, prod: minified from manifest)."""
            if not app.config.get('ASSETS_MINIFIED'):
                return url_for('static', filename=path)
            manifest = _load_manifest()
            if path in manifest:
                return url_for('static', filename='dist/' + manifest[path]['file'])
            # Fallback: try dist/ with minified naming pattern
            return url_for('static', filename=path)

        return dict(asset=asset)

    @app.after_request
    def add_cache_headers(response):
        """Add cache headers for static assets."""
        if request.path.startswith('/static/'):
            if app.config.get('ASSETS_MINIFIED'):
                # Production: cache for 1 year (hashed filenames handle invalidation)
                response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
            else:
                # Development: no cache
                response.headers['Cache-Control'] = 'no-cache'
        return response

    # 错误页面处理
    @app.errorhandler(404)
    def not_found(e):
        return render_template('404.html'), 404

    @app.errorhandler(413)
    def too_large(e):
        from flask import jsonify
        return jsonify({
            "status": "error",
            "message": "上传文件过大，最大支持 512MB。请压缩文件或分拆上传。"
        }), 413

    @app.errorhandler(500)
    def internal_error(e):
        app.logger.exception('Internal Server Error: %s', e)
        # API 请求返回 JSON，浏览器请求返回 HTML
        from flask import request, jsonify
        if request.path.startswith('/api/'):
            return jsonify({
                "status": "error",
                "message": "服务器内部错误，请查看日志。文件可能已损坏或格式不受支持。"
            }), 500
        return render_template('500.html'), 500

    return app
