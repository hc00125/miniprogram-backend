from django.urls import include, path

urlpatterns = [
    path('staff/api/finance/', include('apps.staff_finance.urls')),
    path('', include('apps.staff_console.tests.urls')),
]
