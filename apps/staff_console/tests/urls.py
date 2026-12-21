from django.urls import include, path
try:
    from apps.staff_console import core_urls
except ImportError:
    urlpatterns = []
else:
    urlpatterns = [path('staff/', include(core_urls)), path('', include('config.urls'))]
