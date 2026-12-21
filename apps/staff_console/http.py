import json
import re
from functools import wraps
from django.core.exceptions import ValidationError, PermissionDenied
from django.http import JsonResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.views.decorators.csrf import csrf_exempt
from rest_framework.exceptions import APIException
from .permissions import has_permission, has_console_access

class ConsoleError(Exception):
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)

def ok(data, status=200):
    return JsonResponse({'ok':True, 'data':data}, status=status)

def fail(code, message, status=400):
    return JsonResponse({'ok':False, 'error':{'code':code,'message':message}}, status=status)

def body(request):
    try:
        if len(request.body) > 32000:
            raise ValueError()
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (ValueError, UnicodeDecodeError):
        raise ConsoleError('invalid_request', '请求格式不正确')

def api_endpoint(permission, methods):
    def decorate(func):
        @csrf_exempt  # Real CSRF check below allows the frozen JSON error envelope.
        @wraps(func)
        def wrapped(request, *args, **kwargs):
            if request.method not in methods:
                response = fail('method_not_allowed', '请求方法不支持', 405)
                response['Allow'] = ', '.join(methods)
            elif not request.user.is_authenticated:
                response = fail('authentication_required', '请登录工作台', 401)
            elif not (has_permission(request.user, permission) if permission else has_console_access(request.user)):
                response = fail('permission_denied', '没有此操作权限', 403)
            elif CsrfViewMiddleware(lambda r: None).process_view(request, func, (), {}) is not None:
                response = fail('csrf_failed', '安全校验失败，请刷新页面', 403)
            elif request.method not in ('GET','HEAD','OPTIONS','TRACE') and not re.fullmatch(r'[1-9][0-9]*', request.headers.get('X-Staff-Actor','')):
                response = fail('invalid_actor', '需要当前账号的十进制身份标识', 400)
            elif request.method not in ('GET','HEAD','OPTIONS','TRACE') and request.headers['X-Staff-Actor'] != str(request.user.pk):
                response = fail('identity_changed', '登录账号已变更，请重新登录工作台', 409)
            else:
                try:
                    response = func(request, *args, **kwargs)
                except ConsoleError as exc:
                    response = fail(exc.code, exc.message, exc.status)
                except PermissionDenied:
                    response = fail('permission_denied', '没有此操作权限', 403)
                except ValidationError:
                    response = fail('invalid_request', '输入不符合要求')
                except APIException as exc:
                    response = fail('invalid_request', '操作未完成', exc.status_code)
                except Exception:
                    # Never serialize exceptions/request bodies (including credentials).
                    # Success is never inferred after an unknown failure.
                    response = fail('operation_failed', '操作未完成，请使用原操作号查询结果', 500)
            response['Cache-Control'] = 'private, no-store'
            return response
        return wrapped
    return decorate
