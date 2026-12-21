from functools import wraps
from flask import request
from .response import ValidationError
import re

def validate_json(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not request.is_json:
            raise ValidationError('请求 Content-Type 必须为 application/json')
        return f(*args, **kwargs)
    return decorated_function

def require_params(*required_params):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            data = request.get_json(silent=True) or {}
            missing = []
            for param in required_params:
                if param not in data or data[param] is None:
                    missing.append(param)
            if missing:
                raise ValidationError(f'缺少必填参数: {", ".join(missing)}')
            return f(*args, **kwargs)
        return decorated_function
    return decorator

def validate_pagination(default_page=1, default_page_size=8, max_page_size=100):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            try:
                page = int(request.args.get('page', default_page))
                page_size = int(request.args.get('page_size', default_page_size))
            except ValueError:
                page = default_page
                page_size = default_page_size

            if page < 1:
                page = 1
            if page_size < 1:
                page_size = default_page_size
            if page_size > max_page_size:
                page_size = max_page_size

            kwargs['page'] = page
            kwargs['page_size'] = page_size
            return f(*args, **kwargs)
        return decorated_function
    return decorator

class StringValidator:
    @staticmethod
    def min_length(value, min_len):
        if len(str(value)) < min_len:
            raise ValidationError(f'值必须至少 {min_len} 个字符')
        return value

    @staticmethod
    def max_length(value, max_len):
        if len(str(value)) > max_len:
            raise ValidationError(f'值不能超过 {max_len} 个字符')
        return value

    @staticmethod
    def pattern(value, regex, message='格式不正确'):
        if not re.match(regex, str(value)):
            raise ValidationError(message)
        return value

class ListValidator:
    @staticmethod
    def not_empty(value, message='列表不能为空'):
        if not isinstance(value, list) or len(value) == 0:
            raise ValidationError(message)
        return value

    @staticmethod
    def max_items(value, max_count):
        if len(value) > max_count:
            raise ValidationError(f'列表最多包含 {max_count} 个元素')
        return value

class Validator:
    def __init__(self, value):
        self.value = value

    def validate(self, *validators):
        for validator in validators:
            self.value = validator(self.value)
        return self.value
