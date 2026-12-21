from django.conf import settings
from django.contrib.auth import get_user_model
from .models import StaffAccount

PERMISSIONS = (
    'staff_console.access_console', 'staff_console.manage_accounts',
    'staff_console.view_audit', 'staff_console.credit_boss', 'staff_console.debit_boss',
    'staff_console.review_applications', 'staff_console.review_updates',
    'staff_console.fine_player', 'staff_console.replace_roster', 'dispatch.use_console',
    'staff_console.adjust_renewals', 'staff_console.remove_players',
)

def has_console_access(user):
    if not getattr(settings, 'STAFF_CONSOLE_ENABLED', False) or not user.is_authenticated:
        return False
    current = get_user_model().objects.filter(pk=user.pk, is_active=True).first()
    if current is None:
        return False
    if current.is_superuser:
        return True
    return StaffAccount.objects.filter(user_id=current.pk, enabled=True, permissions__contains=['staff_console.access_console']).exists()

def has_permission(user, full_codename):
    if full_codename not in PERMISSIONS or not has_console_access(user):
        return False
    if get_user_model().objects.filter(pk=user.pk, is_active=True, is_superuser=True).exists():
        return True
    return StaffAccount.objects.filter(user_id=user.pk, enabled=True, permissions__contains=[full_codename]).exists()

def permission_list(user):
    return [p for p in PERMISSIONS if has_permission(user, p)]

def display_name(user):
    account = StaffAccount.objects.filter(user_id=user.pk).first()
    return account.display_name if account else user.get_username()
