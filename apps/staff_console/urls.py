from django.urls import include, path

urlpatterns = [
    path('api/dispatch/targeted/', include('apps.dispatch.targeted_urls')),
    # Specific business names must precede generic UUID operation recovery.
    path('', include('apps.staff_console.business_urls')),
    path('api/finance/', include('apps.staff_finance.urls')),
    path('', include('apps.staff_console.core_urls')),
]
