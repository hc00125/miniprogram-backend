from django.urls import include, path
urlpatterns = [path('staff/', include('apps.staff_console.business_urls')),
               # Include inherited test URL module by reference: core tests append
               # probes there, and its original config URLs cover legacy regressions.
               path('', include('apps.staff_console.tests.urls'))]
