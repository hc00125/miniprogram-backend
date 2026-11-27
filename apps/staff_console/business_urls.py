from django.urls import path
from . import business_views as views
from . import renewal_views, renewal_adjustment_views, renewal_total_views
from apps.dispatch import custom_views
custom_patterns = [
    path('api/dispatch/custom/options/', custom_views.options),
    path('api/dispatch/custom/players/', custom_views.players),
    path('api/dispatch/custom/quote/', custom_views.quote),
    path('api/dispatch/custom/orders/', custom_views.orders),
    path('api/dispatch/custom/submissions/<str:key>/', custom_views.submission),
]
renewal_patterns = [
    path('api/dispatch/orders/<str:order_no>/renewal-total-preview/', renewal_total_views.total_preview),
    path('api/dispatch/orders/<str:order_no>/renewal-total-adjustments/', renewal_total_views.total_adjustment),
    path('api/dispatch/orders/<str:order_no>/renewal-total-adjustments/<uuid:key>/', renewal_total_views.total_recover),
    path('api/dispatch/renewals/<str:renewal_no>/duration-preview/', renewal_adjustment_views.duration_preview),
    path('api/dispatch/renewals/<str:renewal_no>/duration-adjustments/', renewal_adjustment_views.duration_adjustment),
    path('api/dispatch/renewals/<str:renewal_no>/duration-adjustments/<uuid:key>/', renewal_adjustment_views.duration_recover),
    path('api/dispatch/orders/<str:order_no>/renewal-quote/', renewal_views.renewal_quote),
    path('api/dispatch/orders/<str:order_no>/renewals/', renewal_views.renewal_confirm),
    path('api/dispatch/orders/<str:order_no>/renewals/<uuid:key>/', renewal_views.renewal_recover),
]
urlpatterns = [path('api/dispatch/orders/<str:order_no>/complete/', views.dispatch_complete),
               path('api/dispatch/orders/<str:order_no>/cancel/', views.dispatch_cancel),
               path('api/dispatch/claims/', views.dispatch_claims),
               path('api/dispatch/claims/<int:pk>/review/', views.dispatch_review_claim),
               path('api/dispatch/catalog/', views.dispatch_catalog),
               path('api/dispatch/customers/', views.dispatch_customers),
               path('api/dispatch/orders/<str:order_no>/', views.dispatch_order_detail),
               path('api/dispatch/quote/', views.dispatch_quote),
               path('api/dispatch/orders/', views.dispatch_orders),
               path('api/dispatch/submissions/<uuid:key>/', views.dispatch_submission),
               path('api/operations/applications/', views.applications),
               path('api/operations/profile-updates/', views.profile_updates),
               path('api/operations/profile-updates/<int:pk>/review/', views.review_profile_update),
               path('api/operations/applications/<int:pk>/review/', views.review_application),
               path('api/operations/players/', views.players),
               path('api/operations/orders/<str:order_no>/', views.order_detail),
               path('api/operations/orders/<str:order_no>/replace/', views.replace)] + renewal_patterns + custom_patterns
