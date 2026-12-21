from flask import Blueprint, render_template, request, redirect, url_for, current_app, session, jsonify, make_response
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from datetime import datetime
from urllib.parse import urlsplit
import os
import json
import threading

ac = Blueprint('account', __name__)
login_manager = LoginManager()
_USER_INDEX_INIT_DONE = False
_USER_INDEX_INIT_LOCK = threading.Lock()
_db_pool = None
_db_pool_lock = threading.Lock()

_bcrypt = None

def _get_bcrypt():
    global _bcrypt
    if _bcrypt is None:
        try:
            import bcrypt
            _bcrypt = bcrypt
        except ImportError:
            _bcrypt = None
    return _bcrypt


def hash_password(password: str) -> str:
    bc = _get_bcrypt()
    if bc is None:
        return password
    salt = bc.gensalt()
    return bc.hashpw(password.encode('utf-8'), salt).decode('utf-8')


def verify_password(password: str, hashed: str) -> bool:
    bc = _get_bcrypt()
    if bc is None:
        return password == hashed
    try:
        return bc.checkpw(password.encode('utf-8'), hashed.encode('utf-8'))
    except Exception:
        return False


def _get_db_pool():
    global _db_pool
    if _db_pool is not None:
        return _db_pool

    with _db_pool_lock:
        if _db_pool is not None:
            return _db_pool

        import pymysql
        from dbutils.pooled_db import PooledDB
        cfg = current_app.config
        _db_pool = PooledDB(
            creator=pymysql,
            maxconnections=cfg.get('DB_POOL_SIZE', 20),
            mincached=cfg.get('DB_POOL_MIN_CACHED', 5),
            maxcached=cfg.get('DB_POOL_MAX_CACHED', 10),
            blocking=True,
            host=cfg.get('DB_HOST', 'localhost'),
            port=int(cfg.get('DB_PORT', 3306)),
            user=cfg.get('DB_USER', 'root'),
            password=cfg.get('DB_PASSWORD', ''),
            database=cfg.get('DB_NAME', ''),
            charset='utf8mb4',
            cursorclass=pymysql.cursors.DictCursor
        )
        return _db_pool


def _get_db_conn():
    pool = _get_db_pool()
    conn = pool.connection()
    _ensure_user_indexes(conn)
    return conn


class AuthUser(UserMixin):
    def __init__(self, user_id, username, full_name='', email='', role='普通用户', source='db'):
        self.id = str(user_id)
        self.username = username or str(user_id)
        self.full_name = full_name or self.username
        self.email = email or ''
        self.role = role or '普通用户'
        self.source = source

def get_users_file_path():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_dir, 'data', 'users.json')


def _load_file_users():
    try:
        file_path = get_users_file_path()
        if not os.path.exists(file_path):
            return {}
        with open(file_path, 'r', encoding='utf-8') as f:
            users = json.load(f) or {}
        return users if isinstance(users, dict) else {}
    except Exception:
        return {}


def _save_file_users(users):
    file_path = get_users_file_path()
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, 'w', encoding='utf-8') as f:
        json.dump(users, f, ensure_ascii=False, indent=2)


def check_file_user(account, password):
    users = _load_file_users()
    try:
        for uid, user in users.items():
            if (user.get('username') == account or user.get('id') == account):
                stored_hash = user.get('password', '')
                if verify_password(password, stored_hash):
                    return user
    except Exception:
        pass
    return None


def _ensure_user_indexes(conn):
    global _USER_INDEX_INIT_DONE
    if _USER_INDEX_INIT_DONE:
        return
    with _USER_INDEX_INIT_LOCK:
        if _USER_INDEX_INIT_DONE:
            return
        cfg = current_app.config
        schema = cfg.get('DB_NAME')
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT index_name FROM information_schema.statistics "
                "WHERE table_schema=%s AND table_name='user' AND index_name='idx_user_account'",
                (schema,)
            )
            row = cursor.fetchone()
            if not row:
                cursor.execute("CREATE INDEX idx_user_account ON user (account)")
                conn.commit()
            _USER_INDEX_INIT_DONE = True
        finally:
            cursor.close()


def _build_user_from_file(user):
    if not user:
        return None
    return AuthUser(
        user_id=user.get('id') or user.get('username'),
        username=user.get('username') or str(user.get('id') or ''),
        full_name=user.get('full_name') or user.get('username') or '管理员',
        email=user.get('email') or '',
        role=user.get('role') or 'admin',
        source='file'
    )


def _load_user_by_id(user_id):
    uid = str(user_id or '')
    if not uid:
        return None
    users = _load_file_users()
    user = users.get(uid)
    if user:
        return _build_user_from_file(user)
    for _, item in users.items():
        if str(item.get('id', '')) == uid:
            return _build_user_from_file(item)
    try:
        conn = _get_db_conn()
        cursor = conn.cursor()
        cursor.execute('select account, user from user where account=%s limit 1', (uid,))
        row = cursor.fetchone()
        cursor.close()
        conn.close()
        if row:
            return AuthUser(
                user_id=row[0],
                username=row[0],
                full_name=row[1] if len(row) > 1 else row[0],
                source='db'
            )
    except Exception:
        return None
    return None


def _is_safe_next_url(target):
    if not target:
        return False
    ref = urlsplit(request.host_url)
    test = urlsplit(url_for('main.index', _external=True) if target.startswith('//') else request.host_url.rstrip('/') + target if target.startswith('/') else target)
    return test.scheme in ('http', 'https') and ref.netloc == test.netloc


def _with_no_cache_headers(response):
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    response.headers['X-Auth-No-Cache'] = '1'
    return response


@ac.after_app_request
def _apply_auth_no_cache(response):
    endpoint = str(getattr(request, 'endpoint', '') or '')
    if endpoint in {'account.login', 'account.logout'}:
        _with_no_cache_headers(response)
    return response


def init_login_manager(app):
    login_manager.login_view = 'account.login'
    login_manager.login_message = '请先登录'
    login_manager.login_message_category = 'warning'
    login_manager.init_app(app)


@login_manager.user_loader
def load_user(user_id):
    return _load_user_by_id(user_id)


@login_manager.unauthorized_handler
def unauthorized():
    if request.path.startswith('/api/'):
        return jsonify({'success': False, 'message': '未登录'}), 401
    return redirect(url_for('account.login', next=request.url))


mock_user = {
    'id': 1,
    'username': 'admin',
    'email': 'admin@example.com',
    'full_name': '管理员',
    'bio': '系统管理员账户',
    'role': '管理员',
    'created_at': datetime.now(),
    'last_login': datetime.now()
}

@ac.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET':
        return _with_no_cache_headers(make_response(render_template('login.html')))

    account = (request.form.get('account') or '').strip()
    password = request.form.get('password') or ''
    remember = request.form.get('remember') in {'on', 'true', '1', 'yes'}
    next_url = request.args.get('next', '')

    file_user = check_file_user(account, password)
    if file_user:
        user_obj = _build_user_from_file(file_user)
        login_user(user_obj, remember=remember)
        session['username'] = user_obj.username
        return redirect(next_url if _is_safe_next_url(next_url) else url_for('main.index'))

    try:
        conn = _get_db_conn()
        cursor = conn.cursor()
        cursor.execute('select account, password, user from user where account=%s limit 1', (account,))
        row = cursor.fetchone()
        cursor.close()
        conn.close()
        if row:
            stored_hash = str(row[1] if row[1] else '')
            if verify_password(password, stored_hash):
                user_obj = AuthUser(
                    user_id=row[0],
                    username=row[0],
                    full_name=row[2] if len(row) > 2 else row[0],
                    source='db'
                )
                login_user(user_obj, remember=remember)
                session['username'] = user_obj.full_name
                return redirect(next_url if _is_safe_next_url(next_url) else url_for('main.index'))
        return _with_no_cache_headers(make_response(render_template('login.html', error='用户名或密码错误')))
    except Exception as e:
        current_app.logger.exception('登录处理异常: %s', e)
        return jsonify({'success': False, 'message': '系统错误，请稍后重试'}), 500


@ac.route('/profile')
@login_required
def profile():
    user_id = str(current_user.get_id())
    try:
        users = _load_file_users()
        if user_id in users:
            u = users[user_id]
            user_data = {
                'id': u.get('id'),
                'username': u.get('username'),
                'email': u.get('email', ''),
                'full_name': u.get('full_name', '管理员'),
                'bio': '系统管理员账户 (File Based)',
                'role': u.get('role', 'admin'),
                'created_at': datetime.now(),
                'last_login': datetime.now()
            }
            return render_template('profile.html', user=user_data)
    except Exception:
        pass
    try:
        conn = _get_db_conn()
        cursor = conn.cursor()
        cursor.execute('select account, user from user where account=%s limit 1', (user_id,))
        row = cursor.fetchone()
        cursor.close()
        conn.close()
        if row:
            user_data = {
                'id': row[0],
                'username': row[0],
                'email': '',
                'full_name': row[1] if len(row) > 1 else row[0],
                'bio': '',
                'role': '普通用户',
                'created_at': datetime.now(),
                'last_login': datetime.now()
            }
            return render_template('profile.html', user=user_data)
        logout_user()
        session.clear()
        return redirect(url_for('account.login'))
    except Exception as e:
        current_app.logger.exception('获取个人资料失败: %s', e)
        return render_template('profile.html', user=mock_user)


@ac.route('/api/account/update_profile', methods=['POST'])
@login_required
def update_profile():
    return jsonify({'success': True, 'message': '个人资料已更新(注: 当前数据库仅支持基础账户信息)'})


@ac.route('/api/account/users', methods=['GET'])
@login_required
def list_users():
    try:
        page = max(1, int(request.args.get('page', 1)))
    except Exception:
        page = 1
    try:
        page_size = int(request.args.get('page_size', 20))
    except Exception:
        page_size = 20
    page_size = max(1, min(100, page_size))
    query = (request.args.get('q') or '').strip()
    offset = (page - 1) * page_size
    like_prefix = f'{query}%'

    users = []
    total = 0
    conn = None
    cursor = None
    try:
        conn = _get_db_conn()
        cursor = conn.cursor()
        if query:
            cursor.execute(
                'select count(1) from user where account like %s',
                (like_prefix,)
            )
            total_row = cursor.fetchone()
            total = int(total_row[0] if total_row else 0)
            cursor.execute(
                'select account, user from user where account like %s order by account asc limit %s offset %s',
                (like_prefix, page_size, offset)
            )
        else:
            cursor.execute('select count(1) from user')
            total_row = cursor.fetchone()
            total = int(total_row[0] if total_row else 0)
            cursor.execute(
                'select account, user from user order by account asc limit %s offset %s',
                (page_size, offset)
            )
        rows = cursor.fetchall() or []
        users = [
            {'account': r[0], 'name': (r[1] if len(r) > 1 else r[0])}
            for r in rows
        ]
    except Exception as e:
        current_app.logger.exception('分页查询用户列表失败: %s', e)
        return jsonify({'success': False, 'message': '查询失败'}), 500
    finally:
        try:
            if cursor:
                cursor.close()
            if conn:
                conn.close()
        except Exception:
            pass

    return jsonify({
        'success': True,
        'data': users,
        'pagination': {
            'total': total,
            'page': page,
            'page_size': page_size,
            'total_pages': (total + page_size - 1) // page_size
        }
    })


@ac.route('/api/account/change_password', methods=['POST'])
@login_required
def change_password():
    user_id = str(current_user.get_id())
    data = request.get_json() or {}
    current_password = data.get('current_password')
    new_password = data.get('new_password')

    if not new_password or len(new_password) < 6:
        return jsonify({'success': False, 'message': '新密码长度至少为6位'})
    users = _load_file_users()
    if user_id in users:
        stored_hash = users[user_id].get('password', '')
        if not verify_password(current_password, stored_hash):
            return jsonify({'success': False, 'message': '当前密码错误'})
        users[user_id]['password'] = hash_password(new_password)
        _save_file_users(users)
        return jsonify({'success': True, 'message': '密码修改成功'})

    try:
        conn = _get_db_conn()
        cursor = conn.cursor()
        cursor.execute('select password from user where account=%s limit 1', (user_id,))
        row = cursor.fetchone()
        if not row:
            cursor.close()
            conn.close()
            return jsonify({'success': False, 'message': '用户不存在'})
        stored_hash = str(row[0] if row[0] else '')
        if not verify_password(current_password, stored_hash):
            cursor.close()
            conn.close()
            return jsonify({'success': False, 'message': '当前密码错误'})
        new_hash = hash_password(new_password)
        cursor.execute('update user set password=%s where account=%s limit 1', (new_hash, user_id))
        conn.commit()
        cursor.close()
        conn.close()
        return jsonify({'success': True, 'message': '密码修改成功'})
    except Exception as e:
        current_app.logger.exception('修改密码异常: %s', e)
        return jsonify({'success': False, 'message': '系统错误'})


@ac.route('/logout')
def logout():
    try:
        logout_user()
    except Exception:
        pass
    session.clear()
    response = make_response(render_template('login.html'))
    response.delete_cookie('remember_token')
    response.delete_cookie('session')
    return _with_no_cache_headers(response)

@ac.route('/users')
def users():
    return 'users'
