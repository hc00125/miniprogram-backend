from django.conf import settings
from django.contrib.auth import login, logout
from .login_limits import authenticate_console
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.http import require_http_methods
from django.views.decorators.debug import sensitive_post_parameters
from .permissions import has_console_access, permission_list, display_name

@never_cache
@ensure_csrf_cookie
@csrf_protect
@require_http_methods(['GET', 'POST'])
@sensitive_post_parameters('password')
def login_view(request):
    if not getattr(settings, 'STAFF_CONSOLE_ENABLED', False):
        return HttpResponse(status=404)
    error = ''
    if request.method == 'POST':
        username = request.POST.get('username','')
        password = request.POST.get('password','')
        if len(username)>150 or len(password)>1024:
            return HttpResponse(status=400)
        user, limited = authenticate_console(request, username, password)
        if limited:
            response = render(request, 'staff_console/login.html', {'error':'登录尝试过多，请稍后再试'}, status=429)
            response['Retry-After'] = str(getattr(settings,'STAFF_CONSOLE_LOGIN_WINDOW_SECONDS',900))
            return response
        if user and has_console_access(user):
            login(request, user)
            request.session.set_expiry(getattr(settings, 'STAFF_CONSOLE_SESSION_AGE_SECONDS', 28800))
            return redirect('/staff/')
        error = '账号或密码不正确，或未获得工作台访问资格'
    return render(request, 'staff_console/login.html', {'error':error})

@never_cache
@require_http_methods(['GET'])
def index(request):
    if not request.user.is_authenticated:
        return redirect('/staff/login/')
    if not has_console_access(request.user):
        return HttpResponse(status=403)
    return render(request, 'staff_console/index.html', {
        'staff_display_name':display_name(request.user),
        'staff_permissions':permission_list(request.user),
        'staff_actor_id':request.user.pk,
    })

@never_cache
@csrf_protect
@require_http_methods(['POST'])
def logout_view(request):
    logout(request)
    return redirect('/staff/login/')
