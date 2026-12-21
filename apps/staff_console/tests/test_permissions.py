from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser

@override_settings(STAFF_CONSOLE_ENABLED=True)
class AccessTests(TestCase):
    def test_explicit_account_access_and_sensitive_default_off(self):
        from apps.staff_console.models import StaffAccount
        from apps.staff_console.permissions import has_console_access, has_permission
        u = get_user_model().objects.create_user(username='worker')
        self.assertFalse(has_console_access(AnonymousUser()))
        self.assertFalse(has_console_access(u))
        a = StaffAccount.objects.create(user=u, display_name='员工')
        self.assertFalse(has_console_access(u))
        a.permissions = ['staff_console.access_console']
        a.save()
        self.assertTrue(has_console_access(u))
        self.assertFalse(has_permission(u, 'staff_console.credit_boss'))
        self.assertFalse(u.is_staff)
        self.assertFalse(u.is_superuser)

    def test_dispatch_employee_revocation_cannot_use_old_entry(self):
        from apps.staff_console.models import StaffAccount
        from apps.staff_console.permissions import has_console_access
        from apps.dispatch.views import console_access
        from django.contrib.auth.models import Permission
        u = get_user_model().objects.create_user(username='dispatch')
        u.user_permissions.add(Permission.objects.get(codename='use_console', content_type__app_label='dispatch'))
        self.assertTrue(console_access(u))  # unchanged legacy behavior
        a = StaffAccount.objects.create(user=u, display_name='员工', permissions=['staff_console.access_console','dispatch.use_console'])
        self.assertTrue(console_access(u))
        a.enabled = False
        a.save()
        self.assertFalse(console_access(u))
        a.enabled = True
        a.permissions = ['dispatch.use_console']
        a.save()
        self.assertFalse(console_access(u))
        self.assertFalse(has_console_access(u))
        a.permissions = ['staff_console.access_console']
        a.save()
        self.assertFalse(console_access(u))

    def test_request_fresh_privileges_and_global_disable(self):
        from apps.staff_console.models import StaffAccount
        from apps.staff_console.permissions import has_console_access, has_permission
        u = get_user_model().objects.create_user(username='fresh')
        a = StaffAccount.objects.create(user=u, display_name='员工', permissions=['staff_console.access_console','staff_console.credit_boss'])
        self.assertTrue(has_permission(u, 'staff_console.credit_boss'))
        a.permissions = []
        a.save()
        self.assertFalse(has_console_access(u))
        with override_settings(STAFF_CONSOLE_ENABLED=False):
            self.assertFalse(has_console_access(u))
        get_user_model().objects.filter(pk=u.pk).update(is_active=False)
        self.assertFalse(has_console_access(u))
