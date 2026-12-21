from flask import jsonify
from functools import wraps

class APIResponse:
    @staticmethod
    def success(data=None, message='操作成功', code=200):
        response = {
            'ok': True,
            'code': code,
            'message': message
        }
        if data is not None:
            response['data'] = data
        return jsonify(response), code

    @staticmethod
    def error(message='操作失败', code=400, errors=None):
        response = {
            'ok': False,
            'code': code,
            'message': message
        }
        if errors:
            response['errors'] = errors
        return jsonify(response), code

    @staticmethod
    def paginated(items, total, page, page_size, total_pages):
        return jsonify({
            'ok': True,
            'code': 200,
            'data': items,
            'pagination': {
                'total': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            }
        }), 200

class APIError(Exception):
    def __init__(self, message, code=400, errors=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.errors = errors

    def to_response(self):
        return APIResponse.error(self.message, self.code, self.errors)

class ValidationError(APIError):
    def __init__(self, message, errors=None):
        super().__init__(message, 400, errors)

class NotFoundError(APIError):
    def __init__(self, message='资源不存在'):
        super().__init__(message, 404)

class UnauthorizedError(APIError):
    def __init__(self, message='未授权访问'):
        super().__init__(message, 401)

class ForbiddenError(APIError):
    def __init__(self, message='禁止访问'):
        super().__init__(message, 403)

class ConflictError(APIError):
    def __init__(self, message='资源冲突'):
        super().__init__(message, 409)

def handle_api_errors(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        try:
            return f(*args, **kwargs)
        except ValidationError as e:
            return e.to_response()
        except NotFoundError as e:
            return e.to_response()
        except UnauthorizedError as e:
            return e.to_response()
        except ForbiddenError as e:
            return e.to_response()
        except ConflictError as e:
            return e.to_response()
        except APIError as e:
            return e.to_response()
        except Exception as e:
            return APIResponse.error(f'服务器内部错误: {str(e)}', 500)
    return decorated_function
