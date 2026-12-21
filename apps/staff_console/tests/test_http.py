from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.urls import path

class HttpTests(TestCase):
    def test_guard_session_methods_permission_and_real_csrf(self):
        from apps.staff_console.http import api_endpoint, ok
        from apps.staff_console.models import StaffAccount
        from apps.staff_console.tests import urls
        @api_endpoint('staff_console.credit_boss', ['GET', 'POST'])
        def target(request):
            return ok({'value':'1.0'})
        urls.urlpatterns.append(path('probe/', target))
        from django.urls import clear_url_caches
        clear_url_caches()
        c = Client(enforce_csrf_checks=True)
        self.assertEqual(c.get('/probe/').status_code, 401)
        u = get_user_model().objects.create_user(username='web')
        a = StaffAccount.objects.create(user=u,display_name='员工',permissions=['staff_console.access_console'])
        c.force_login(u)
        self.assertEqual(c.get('/probe/').status_code,403)
        a.permissions.append('staff_console.credit_boss'); a.save()
        self.assertEqual(c.get('/probe/').json(), {'ok':True,'data':{'value':'1.0'}})
        self.assertEqual(c.post('/probe/', '{}',content_type='application/json').status_code,403)
        self.assertEqual(c.put('/probe/', '{}',content_type='application/json').status_code,405)
        a.enabled=False; a.save()
        self.assertEqual(c.get('/probe/').status_code,403)

    def test_unexpected_failure_is_standard_json_and_does_not_expose_secrets(self):
        from apps.staff_console.http import api_endpoint
        from apps.staff_console.tests import urls
        from apps.staff_console.models import StaffAccount
        from django.urls import clear_url_caches
        @api_endpoint(None,['GET'])
        def failing(request):
            raise RuntimeError('password-should-never-leak')
        urls.urlpatterns.append(path('failing/',failing));clear_url_caches()
        user=get_user_model().objects.create_user(username='error-worker')
        StaffAccount.objects.create(user=user,display_name='员工',permissions=['staff_console.access_console'])
        c=Client(raise_request_exception=False);c.force_login(user)
        r=c.get('/failing/')
        self.assertEqual(r.status_code,500)
        self.assertEqual(r['Content-Type'],'application/json')
        self.assertFalse(r.json()['ok'])
        self.assertNotIn('password-should-never-leak',r.content.decode())
