from django.conf import settings
from django.http import HttpResponse


class StaffConsoleSecurityMiddleware:
    """Scope new transport/cookie protection to staff, not existing APIs.

    Run before SessionMiddleware so cookie flags are applied after that
    middleware has created the response cookies. Trust is_secure() only under
    the deployment's existing, correctly configured trusted proxy boundary.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not (request.path == '/staff' or request.path.startswith('/staff/')):
            return self.get_response(request)
        if not getattr(settings, 'STAFF_CONSOLE_ENABLED', False):
            response = HttpResponse(status=404)
        elif getattr(settings, 'STAFF_CONSOLE_REQUIRE_HTTPS', True) and not request.is_secure():
            response = HttpResponse('客服工作台必须使用HTTPS连接', status=403)
        else:
            response = self.get_response(request)
        response['Cache-Control'] = 'private, no-store'
        response['X-Content-Type-Options'] = 'nosniff'
        response['X-Frame-Options'] = 'DENY'
        if getattr(settings, 'STAFF_CONSOLE_REQUIRE_HTTPS', True):
            for name in (settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME):
                if name in response.cookies:
                    response.cookies[name]['secure'] = True
                    response.cookies[name]['samesite'] = 'Lax'
            if settings.SESSION_COOKIE_NAME in response.cookies:
                response.cookies[settings.SESSION_COOKIE_NAME]['httponly'] = True
        return response
