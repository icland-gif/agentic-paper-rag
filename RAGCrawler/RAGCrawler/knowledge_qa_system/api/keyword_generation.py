from flask import Blueprint, request, render_template, jsonify
from .response import APIResponse, handle_api_errors, ValidationError
from .validators import validate_json, require_params
from .keyword_services import KeywordGenerationService, ExtractionHistoryService

gen = Blueprint('gen', __name__)


@gen.route('/gen', methods=['GET', 'POST'])
@gen.route('/keywords', methods=['GET', 'POST'])
def generate():
    if request.method == "GET":
        return render_template('keywords.html')

    key = request.form.get('key', '').strip()
    count_str = request.form.get('count')
    context = (request.form.get('context') or '').strip()

    if not key:
        return '生成失败：关键词不能为空'

    try:
        count = int(count_str) if count_str else 15
    except ValueError:
        count = 15

    if count < 5:
        count = 5
    if count > 50:
        count = 50

    try:
        normalized, parts = KeywordGenerationService.generate_keywords(key, count, context)
        KeywordGenerationService.save_generated_keywords(key, parts, normalized)
        return normalized
    except ValueError as e:
        return f'生成失败：{str(e)}'
    except RuntimeError as e:
        return f'生成失败：{str(e)}'
    except Exception as e:
        return f'生成失败：{str(e)}'


@gen.route('/keywords/history', methods=['GET'])
@handle_api_errors
def get_history():
    try:
        limit = int(request.args.get('limit', 15))
    except ValueError:
        limit = 15

    if limit < 1:
        limit = 1
    if limit > 50:
        limit = 50

    records = ExtractionHistoryService.get_history(limit=limit)

    return APIResponse.success(records, '获取成功')


@gen.route('/keywords/history/add', methods=['POST'])
@validate_json
@require_params('keywords')
@handle_api_errors
def add_history():
    data = request.get_json()
    domain = (data.get('domain') or '').strip() or '未命名主题'
    keywords = data.get('keywords')

    if not isinstance(keywords, list):
        raise ValidationError('关键词必须是数组类型')

    if not keywords:
        raise ValidationError('关键词列表不能为空')

    record = ExtractionHistoryService.add_extraction_history(domain, keywords)

    return APIResponse.success(record, '保存成功')


@gen.route('/gen/api', methods=['POST'])
@validate_json
@require_params('key')
@handle_api_errors
def generate_api():
    data = request.get_json()
    key = data.get('key', '').strip()
    count = data.get('count', 15)
    context = (data.get('context') or '').strip()

    if not key:
        raise ValidationError('关键词不能为空')

    try:
        count = int(count)
    except ValueError:
        count = 15

    if count < 5:
        count = 5
    if count > 50:
        count = 50

    try:
        normalized, parts = KeywordGenerationService.generate_keywords(key, count, context)
        KeywordGenerationService.save_generated_keywords(key, parts, normalized)

        return APIResponse.success({
            'raw': normalized,
            'keywords': parts,
            'domain': key
        }, '生成成功')
    except ValueError as e:
        raise ValidationError(str(e))
    except RuntimeError as e:
        return APIResponse.error(str(e), 500)
