from django.urls import path

from apps.common.account_guard import require_operational

from . import views

urlpatterns = [
    path('overview', views.overview),
    path('settlements', views.settlements),
    path('withdrawals/diamond/<str:request_id>', views.diamond_withdrawal_receipt),
    path('withdrawals/<str:withdrawal_no>/account', require_operational(views.withdrawal_account)),
    path('withdrawals', require_operational(views.withdrawals)),
]
