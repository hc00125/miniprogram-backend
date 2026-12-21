from django.contrib import admin
from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.admin_api.daily_billing import daily_billing_view
from apps.dispatch.claims import client_claims
from apps.common.wechat_callbacks import content_security_callback
from apps.patronage.announcements import announcements
from apps.orders.rankings import rankings


@api_view(['GET'])
@permission_classes([AllowAny])
def health(_request):
    return Response({'status': 'ok'})


urlpatterns = [
    path('api/rankings/', rankings, name='rankings'),
    path('api/announcements/', announcements, name='announcements'),
    path('dispatch/', include('apps.dispatch.urls')),
    path('staff/', include('apps.staff_console.urls')),
    path('api/client/history-claims/', client_claims),
    path('admin/daily-billing/', admin.site.admin_view(daily_billing_view), name='admin_daily_billing'),
    path('admin/', admin.site.urls),
    path('api/health', health),
    path('', include('apps.kook_integration.urls')),
    path('api/wechat/content-security-callback', content_security_callback),
    path('api/client/', include('apps.accounts.urls')),
    path('api/client/wallet/', include('apps.wallet.urls')),
    path('api/catalog/', include('apps.catalog.urls')),
    path('api/gifts/', include('apps.gifts.urls')),
    path('api/patronage/', include('apps.patronage.urls')),
    path('api/boss/', include('apps.orders.boss_urls')),
    path('api/player/', include('apps.players.urls')),
    path('api/player/earnings/', include('apps.earnings.urls')),
    path('api/pay/', include('apps.payments.urls')),
    path('api/support/', include('apps.support.urls')),
    path('api/chat/', include('apps.chat.urls')),
    path('api/admin/', include('apps.admin_api.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

try:
    from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
except ImportError:
    pass
else:
    urlpatterns += [
        path('api/schema', SpectacularAPIView.as_view(), name='schema'),
        path('api/docs', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
    ]
