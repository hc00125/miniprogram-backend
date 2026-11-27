from pathlib import Path
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import resolve
from apps.staff_console.models import StaffAccount


@override_settings(ROOT_URLCONF='config.urls', STAFF_CONSOLE_REQUIRE_HTTPS=False)
class FinalEntrypointTests(TestCase):
    def test_config_installs_apps_default_off_and_private_root(self):
        from config import settings as base
        self.assertIn('apps.staff_console', base.INSTALLED_APPS)
        self.assertIn('apps.staff_finance', base.INSTALLED_APPS)
        self.assertFalse(base.STAFF_CONSOLE_ENABLED)
        self.assertTrue(base.STAFF_CONSOLE_REQUIRE_HTTPS)
        self.assertEqual(base.STAFF_CONSOLE_SESSION_AGE_SECONDS, 28800)
        private = Path(base.STAFF_CONSOLE_PRIVATE_ROOT).resolve()
        self.assertFalse(private.is_relative_to(Path(base.MEDIA_ROOT).resolve()))
        self.assertFalse(private.is_relative_to(Path(base.BASE_DIR).resolve()))

    def test_final_routes_resolve_business_before_uuid_recovery(self):
        cases = {
            '/staff/api/operations/applications/': 'applications',
            '/staff/api/operations/profile-updates/': 'profile_updates',
            '/staff/api/operations/players/': 'players',
            '/staff/api/finance/boss-adjustments/': 'boss_adjustment',
            '/staff/api/operations/11111111-1111-4111-8111-111111111111/': 'operation_detail',
            '/staff/api/password/change/': 'change_password',
        }
        for url, name in cases.items():
            with self.subTest(url=url): self.assertEqual(resolve(url).func.__name__, name)
        self.assertEqual(Client().get('/staff/login/').status_code, 200)

    @override_settings(STAFF_CONSOLE_ENABLED=False)
    def test_disabled_all_staff_paths_hidden_without_side_effects(self):
        c=Client()
        for url in ['/staff/', '/staff/login/', '/staff/logout/', '/staff/api/me/', '/staff/api/dispatch/catalog/', '/staff/api/finance/bosses/']:
            self.assertEqual(c.get(url).status_code, 404, url)
        self.assertEqual(c.post('/staff/login/', {}).status_code,404)
        self.assertEqual(c.get('/api/health').status_code,200)

    @override_settings(STAFF_CONSOLE_REQUIRE_HTTPS=True)
    def test_https_guard_rejects_plain_staff_but_not_other_endpoints(self):
        self.assertEqual(Client().get('/staff/login/').status_code,403)
        self.assertEqual(Client().get('/staff/login/',secure=True).status_code,200)
        self.assertEqual(Client().get('/api/health').status_code,200)

    @override_settings(STAFF_CONSOLE_REQUIRE_HTTPS=True,SESSION_COOKIE_SECURE=False,CSRF_COOKIE_SECURE=False,STAFF_CONSOLE_SESSION_AGE_SECONDS=600)
    def test_secure_staff_cookies_and_actual_login_session_expiry(self):
        u=get_user_model().objects.create_user(username='entry-cs',password='Only-Isolated-Fixture-42!')
        StaffAccount.objects.create(user=u,display_name='隔离客服',permissions=['staff_console.access_console'])
        c=Client(enforce_csrf_checks=True);r=c.get('/staff/login/',secure=True)
        self.assertEqual(r.status_code,200)
        self.assertTrue(c.cookies['csrftoken']['secure'])
        token=c.cookies['csrftoken'].value
        r=c.post('/staff/login/',{'username':u.username,'password':'Only-Isolated-Fixture-42!','csrfmiddlewaretoken':token},secure=True,HTTP_REFERER='https://testserver/staff/login/')
        self.assertEqual(r.status_code,302)
        self.assertTrue(c.cookies['sessionid']['secure'])
        self.assertTrue(c.cookies['sessionid']['httponly'])
        self.assertEqual(c.session.get_expiry_age(),600)
        self.assertEqual(r['Cache-Control'],'private, no-store')
