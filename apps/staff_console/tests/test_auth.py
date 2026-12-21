from pathlib import Path
from django.conf import settings
from django.test import TestCase, Client, override_settings
from django.contrib.auth import get_user_model
from apps.staff_console.models import StaffAccount

KIT = Path(settings.STAFF_CONSOLE_PRIVATE_ROOT).parent
TEMPLATES = [dict(settings.TEMPLATES[0], DIRS=[str(KIT/'templates')])]

@override_settings(TEMPLATES=TEMPLATES)
class AuthTests(TestCase):
    def setUp(self):
        self.u=get_user_model().objects.create_user(username='login-worker',password='valid-secret-pass')
        StaffAccount.objects.create(user=self.u,display_name='客服名',permissions=['staff_console.access_console'])

    def test_real_session_login_csrf_logout_and_context(self):
        from apps.staff_console import core_urls
        c=Client(enforce_csrf_checks=True)
        r=c.get('/staff/login/')
        self.assertEqual(r.status_code,200)
        self.assertNotIn('valid-secret-pass',r.content.decode())
        self.assertEqual(c.post('/staff/login/',{'username':self.u.username,'password':'valid-secret-pass'}).status_code,403)
        token=c.cookies['csrftoken'].value
        r=c.post('/staff/login/',{'username':self.u.username,'password':'valid-secret-pass','csrfmiddlewaretoken':token})
        self.assertEqual(r.status_code,302)
        self.assertEqual(str(c.session['_auth_user_id']),str(self.u.pk))
        r=c.get('/staff/')
        self.assertEqual(r.context['staff_display_name'],'客服名')
        self.assertEqual(r.context['staff_actor_id'],self.u.pk)
        self.assertEqual(r.context['staff_permissions'],['staff_console.access_console'])
        self.assertEqual(c.get('/staff/logout/').status_code,405)
        self.assertEqual(c.post('/staff/logout/').status_code,403)
        self.assertEqual(c.post('/staff/logout/',{'csrfmiddlewaretoken':c.cookies['csrftoken'].value}).status_code,302)
        self.assertNotIn('_auth_user_id',c.session)

    def test_login_does_not_require_dispatch_and_owner_without_staff_is_rejected(self):
        from apps.staff_console import core_urls
        c=Client()
        self.assertEqual(c.post('/staff/login/',{'username':self.u.username,'password':'valid-secret-pass'}).status_code,302)
        outsider=get_user_model().objects.create_user(username='boss',password='valid-secret-pass')
        c=Client()
        self.assertEqual(c.post('/staff/login/',{'username':outsider.username,'password':'valid-secret-pass'}).status_code,200)
        self.assertNotIn('_auth_user_id',c.session)

    @override_settings(STAFF_CONSOLE_LOGIN_MAX_ATTEMPTS=3)
    def test_persistent_login_throttle_blocks_even_correct_password(self):
        from apps.staff_console.models import LoginThrottle
        for _ in range(3):
            r=Client().post('/staff/login/',{'username':self.u.username,'password':'wrong'})
            self.assertEqual(r.status_code,200)
        r=Client().post('/staff/login/',{'username':self.u.username,'password':'valid-secret-pass'})
        self.assertEqual(r.status_code,429)
        self.assertTrue(LoginThrottle.objects.exists())
        self.assertNotIn('wrong',str(list(LoginThrottle.objects.values())))
        self.assertNotIn(self.u.username,str(list(LoginThrottle.objects.values())))

    def test_overlength_username_is_not_silently_truncated_into_another_account(self):
        username='a'*150
        user=get_user_model().objects.create_user(username=username,password='valid-secret-pass')
        StaffAccount.objects.create(user=user,display_name='长账号',permissions=['staff_console.access_console'])
        c=Client()
        r=c.post('/staff/login/',{'username':username+'EXTRA','password':'valid-secret-pass'})
        self.assertEqual(r.status_code,400)
        self.assertNotIn('_auth_user_id',c.session)

    @override_settings(SESSION_COOKIE_SECURE=True,CSRF_COOKIE_SECURE=True)
    def test_https_login_uses_secure_cookies_and_disabled_staff_session_is_blocked(self):
        c=Client(enforce_csrf_checks=True)
        c.get('/staff/login/',secure=True)
        self.assertTrue(c.cookies['csrftoken']['secure'])
        response=c.post('/staff/login/',{'username':self.u.username,'password':'valid-secret-pass','csrfmiddlewaretoken':c.cookies['csrftoken'].value},secure=True,HTTP_REFERER='https://testserver/staff/login/')
        self.assertEqual(response.status_code,302)
        self.assertTrue(c.cookies['sessionid']['secure'])
        self.assertTrue(c.cookies['sessionid']['httponly'])
        StaffAccount.objects.filter(user=self.u).update(enabled=False)
        self.assertEqual(c.get('/staff/',secure=True).status_code,403)
        self.assertEqual(c.get('/staff/api/me/',secure=True).status_code,403)

    @override_settings(STAFF_CONSOLE_ENABLED=False)
    def test_global_disabled_login_cannot_create_session(self):
        c=Client()
        self.assertEqual(c.get('/staff/login/').status_code,404)
        self.assertEqual(c.post('/staff/login/',{'username':self.u.username,'password':'valid-secret-pass'}).status_code,404)
        self.assertNotIn('_auth_user_id',c.session)
