from django.test import TestCase
from django.apps import apps
from django.contrib.auth import get_user_model
from apps.staff_console.models import StaffAccount

class StartupTests(TestCase):
    def test_ready_has_no_queries_or_implicit_existing_user_grants(self):
        get_user_model().objects.create_user(username='existing-ungranted')
        with self.assertNumQueries(0):
            apps.get_app_config('staff_console').ready()
        self.assertFalse(StaffAccount.objects.exists())
