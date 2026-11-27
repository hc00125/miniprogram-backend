from django.urls import path
from . import targeted_views as views
urlpatterns=[path('players/',views.players),path('listings/',views.listings),path('quote/',views.quote),path('orders/',views.create),
    path('orders/<str:order_no>/cancel/',views.cancel),
    path('orders/<str:order_no>/refund-complete/',views.complete)]
