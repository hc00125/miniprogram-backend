from django.urls import path
from . import auth, accounts, audit_views, evidence, player_removals

urlpatterns = [
    path('api/player-removals/search/', player_removals.search),
    path('api/player-removals/preview/', player_removals.preview),
    path('api/player-removals/action/', player_removals.action),
    path('api/password/change/',accounts.change_password,name='staff_password_change'),
    path('api/evidence/',evidence.upload,name='staff_evidence_upload'),
    path('api/evidence/<str:evidence_id>/file/',evidence.download,name='staff_evidence_file'),
    path('api/operations/<str:operation_id>/',audit_views.operation_detail,name='staff_operation'),
    path('api/audit/',audit_views.audit_list,name='staff_audit'),
    path('api/accounts/<int:user_id>/<str:kind>/',accounts.account_mutation,name='staff_account_mutation'),
    path('api/me/',accounts.me,name='staff_me'),
    path('api/accounts/',accounts.accounts,name='staff_accounts'),
    path('login/',auth.login_view,name='staff_login'),
    path('',auth.index,name='staff_index'),
    path('logout/',auth.logout_view,name='staff_logout'),
]
