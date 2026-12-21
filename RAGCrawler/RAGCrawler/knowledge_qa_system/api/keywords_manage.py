from flask import Blueprint, render_template, jsonify, request, send_file, make_response
import io
import os
from .response import APIResponse, handle_api_errors, ValidationError, NotFoundError, ConflictError
from .validators import validate_json, require_params, validate_pagination
from .services import KeywordSessionService

kman = Blueprint('kman', __name__)


@kman.route('/keywords-manage', methods=['GET'], endpoint='keywords_manage')
@handle_api_errors
def manage_page():
    page = int(request.args.get('page', 1))
    page_size = int(request.args.get('page_size', 8))

    if page < 1:
        page = 1
    if page_size < 1:
        page_size = 8
    if page_size > 100:
        page_size = 100

    pagination = KeywordSessionService.get_all_sessions(page=page, page_size=page_size)

    resp = make_response(render_template(
        'keywords_manage.html',
        records=pagination['items'],
        total=pagination['total'],
        page=pagination['page'],
        page_size=pagination['page_size'],
        total_pages=pagination['total_pages']
    ))
    resp.headers['Cache-Control'] = 'private, max-age=120, must-revalidate'
    return resp


@kman.route('/keywords-manage/sessions', methods=['GET'])
@handle_api_errors
def list_sessions():
    page = int(request.args.get('page', 1))
    page_size = int(request.args.get('page_size', 8))

    if page < 1:
        page = 1
    if page_size < 1:
        page_size = 8
    if page_size > 100:
        page_size = 100

    pagination = KeywordSessionService.get_all_sessions(page=page, page_size=page_size)

    return APIResponse.paginated(
        pagination['items'],
        pagination['total'],
        pagination['page'],
        pagination['page_size'],
        pagination['total_pages']
    )


@kman.route('/keywords-manage/session/get', methods=['POST'])
@validate_json
@require_params('id')
@handle_api_errors
def get_session():
    data = request.get_json()
    sid = data.get('id', '').strip()

    if not sid:
        raise ValidationError('会话ID不能为空')

    session = KeywordSessionService.get_session(sid)
    if not session:
        raise NotFoundError('会话记录不存在')

    return APIResponse.success(session, '获取成功')


@kman.route('/keywords-manage/session/update', methods=['POST'])
@validate_json
@require_params('id')
@handle_api_errors
def update_session():
    data = request.get_json()
    sid = data.get('id', '').strip()
    name = (data.get('name') or '').strip()
    keywords = data.get('keywords')

    if not sid:
        raise ValidationError('会话ID不能为空')

    session = KeywordSessionService.get_session(sid)
    if not session:
        raise NotFoundError('会话记录不存在')

    if keywords is not None and not isinstance(keywords, list):
        raise ValidationError('关键词必须是数组类型')

    success = KeywordSessionService.update_session(sid, keywords, name)
    if not success:
        raise ConflictError('更新会话失败')

    return APIResponse.success(message='更新成功')


@kman.route('/keywords-manage/session/rename', methods=['POST'])
@validate_json
@require_params('id', 'name')
@handle_api_errors
def rename_session():
    data = request.get_json()
    sid = data.get('id', '').strip()
    new_name = data.get('name', '').strip()

    if not sid:
        raise ValidationError('会话ID不能为空')

    if not new_name:
        raise ValidationError('新名称不能为空')

    session = KeywordSessionService.get_session(sid)
    if not session:
        raise NotFoundError('会话记录不存在')

    success = KeywordSessionService.update_session(sid, name=new_name)
    if not success:
        raise ConflictError('重命名失败')

    return APIResponse.success(message='重命名成功')


@kman.route('/keywords-manage/session/delete', methods=['POST'])
@validate_json
@require_params('id')
@handle_api_errors
def delete_session():
    data = request.get_json()
    sid = data.get('id', '').strip()

    if not sid:
        raise ValidationError('会话ID不能为空')

    session = KeywordSessionService.get_session(sid)
    if not session:
        raise NotFoundError('会话记录不存在')

    success = KeywordSessionService.delete_session(sid)
    if not success:
        raise ConflictError('删除失败')

    return APIResponse.success(message='删除成功')


@kman.route('/api/keywords_manage/delete_batch', methods=['POST'])
@validate_json
@handle_api_errors
def batch_delete():
    data = request.get_json()
    ids = data.get('ids', [])

    if not isinstance(ids, list):
        raise ValidationError('ids必须是数组类型')

    if not ids:
        raise ValidationError('ids数组不能为空')

    deleted = KeywordSessionService.batch_delete_sessions(ids)

    return APIResponse.success(message=f'成功删除 {deleted} 条记录')


@kman.route('/keywords-manage/add', methods=['POST'])
@validate_json
@handle_api_errors
def add_keywords():
    data = request.get_json()
    items = data.get('keywords', [])
    source = (data.get('source') or '').strip()

    if not isinstance(items, list):
        raise ValidationError('关键词必须是数组类型')

    if not items:
        raise ValidationError('关键词列表不能为空')

    KeywordSessionService.create_session(source, items)

    return APIResponse.success(message='添加成功')


@kman.route('/keywords-manage/delete', methods=['POST'])
@validate_json
@require_params('keyword')
@handle_api_errors
def delete_keyword():
    data = request.get_json()
    kw = data.get('keyword', '').strip()

    if not kw:
        raise ValidationError('关键词不能为空')

    success = KeywordSessionService.delete_keyword(kw)
    if not success:
        raise ConflictError('删除失败')

    return APIResponse.success(message='删除成功')


@kman.route('/keywords-manage/export', methods=['GET'])
@handle_api_errors
def export_keywords():
    keywords = KeywordSessionService.export_keywords()

    buf = io.StringIO()
    buf.write('\n'.join(keywords))
    buf.seek(0)

    return send_file(
        io.BytesIO(buf.getvalue().encode('utf-8')),
        as_attachment=True,
        download_name='keywords.txt',
        mimetype='text/plain; charset=utf-8'
    )
