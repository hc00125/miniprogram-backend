import json
from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from apps.staff_console.models import StaffAccount

class PaginationTests(TestCase):
    def test_accounts_all_pages_are_user_ids_without_200_cap(self):
        admin=get_user_model().objects.create_superuser(username='pagination-admin')
        c=Client(); c.force_login(admin)
        expected=[]
        for i in range(207):
            u=get_user_model().objects.create_user(username='page-worker-%03d'%i)
            StaffAccount.objects.create(user=u,display_name=str(i),permissions=['staff_console.access_console'])
            expected.append(u.pk)
        first=c.get('/staff/api/accounts/').json()['data']
        self.assertEqual(len(first['results']),25)
        self.assertEqual((first['page'],first['pages'],first['count']),(1,9,207))
        ids=[]
        for page in range(1,10):
            data=c.get('/staff/api/accounts/',{'page':page}).json()['data']
            self.assertEqual(data['page'],page)
            ids.extend(row['id'] for row in data['results'])
        self.assertEqual(ids,expected)

class ActorHeaderTests(TestCase):
    def setUp(self):
        from django.urls import path, clear_url_caches
        from apps.staff_console.http import api_endpoint, ok
        from apps.staff_console.tests import urls
        self.calls=[]
        @api_endpoint(None,['GET','POST','PUT','PATCH','DELETE'])
        def probe(request):
            self.calls.append(request.user.pk)
            return ok({'actor_id':request.user.pk})
        self.route=path('v11-actor/',probe)
        urls.urlpatterns.append(self.route); clear_url_caches()
        self.addCleanup(lambda: (urls.urlpatterns.remove(self.route),clear_url_caches()))
        self.user=get_user_model().objects.create_superuser(username='actor-admin')
        self.c=Client(enforce_csrf_checks=True); self.c.force_login(self.user)
        self.c.get('/staff/')
        self.token=self.c.cookies['csrftoken'].value

    def test_every_unsafe_method_requires_exact_decimal_actor(self):
        for method in ['post','put','patch','delete']:
            for value in [None,'',' 1','01','+1','1.0','1e0','０１']:
                headers={'HTTP_X_CSRFTOKEN':self.token}
                if value is not None: headers['HTTP_X_STAFF_ACTOR']=value
                r=getattr(self.c,method)('/v11-actor/','{}',content_type='application/json',**headers)
                self.assertEqual(r.status_code,400)
            r=getattr(self.c,method)('/v11-actor/','{}',content_type='application/json',HTTP_X_CSRFTOKEN=self.token,HTTP_X_STAFF_ACTOR=str(self.user.pk+1))
            self.assertEqual(r.status_code,409)
            self.assertEqual(r.json()['error']['code'],'identity_changed')
            r=getattr(self.c,method)('/v11-actor/','{}',content_type='application/json',HTTP_X_CSRFTOKEN=self.token,HTTP_X_STAFF_ACTOR=str(self.user.pk))
            self.assertEqual(r.status_code,200)
        self.assertEqual(self.calls,[self.user.pk]*4)
        self.assertEqual(self.c.get('/v11-actor/').status_code,200)

    def test_actor_header_does_not_replace_csrf_or_accept_switched_session(self):
        headers={'HTTP_X_STAFF_ACTOR':str(self.user.pk)}
        self.assertEqual(self.c.post('/v11-actor/','{}',content_type='application/json',**headers).status_code,403)
        other=get_user_model().objects.create_superuser(username='switched-admin')
        self.c.force_login(other)
        r=self.c.post('/v11-actor/','{}',content_type='application/json',HTTP_X_CSRFTOKEN=self.token,**headers)
        self.assertEqual(r.status_code,409)
        self.assertEqual(self.calls,[])

class SelfPasswordTests(TestCase):
    def setUp(self):
        import uuid
        self.old='Synthetic-Old-Only!42'
        self.new='Synthetic-New-Only!73'
        self.user=get_user_model().objects.create_user(username='self-password',password=self.old)
        StaffAccount.objects.create(user=self.user,display_name='本人',permissions=['staff_console.access_console'])
        self.c=Client(enforce_csrf_checks=True); self.c.force_login(self.user)
        self.other=Client(); self.other.force_login(self.user)
        self.c.get('/staff/')
        self.data={'operation_id':str(uuid.uuid4()),'current_password':self.old,'new_password':self.new}

    def post(self, data=None, **headers):
        headers.setdefault('HTTP_X_CSRFTOKEN',self.c.cookies['csrftoken'].value)
        headers.setdefault('HTTP_X_STAFF_ACTOR',str(self.user.pk))
        return self.c.post('/staff/api/password/change/',json.dumps(data or self.data),content_type='application/json',**headers)

    def test_self_change_retains_current_session_revokes_other_and_has_private_replay(self):
        from apps.staff_console.models import Operation
        r=self.post()
        self.assertEqual(r.status_code,200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.new))
        self.assertFalse(self.user.check_password(self.old))
        self.assertEqual(self.c.get('/staff/api/me/').status_code,200)
        self.assertEqual(self.other.get('/staff/api/me/').status_code,401)
        op=Operation.objects.get(pk=self.data['operation_id'])
        self.assertEqual(op.actor_id,self.user.pk)
        self.assertEqual(op.status,'succeeded')
        for secret in [self.old,self.new,self.user.password,op.request_digest]:
            self.assertNotIn(secret,r.content.decode())
            self.assertNotIn(secret,json.dumps([op.payload,op.before,op.after,op.result]))
        original_hash=self.user.password
        replay=self.post()
        self.assertEqual(replay.status_code,200)
        self.assertTrue(replay.json()['data']['replayed'])
        self.user.refresh_from_db(); self.assertEqual(self.user.password,original_hash)
        self.assertEqual(self.c.get('/staff/api/accounts/').status_code,403)

    def test_wrong_current_password_weak_new_uuid_and_identity_leave_no_mutation(self):
        import uuid
        from apps.staff_console.models import Operation
        invalid=[dict(current_password='Synthetic-Wrong!'),dict(new_password='short'),dict(new_password='1234567890'),dict(new_password='password123'),dict(new_password=self.user.username),dict(operation_id='not-a-uuid'),dict(new_password=123)]
        for changes in invalid:
            data={**self.data,'operation_id':str(uuid.uuid4()),**changes}
            r=self.post(data)
            self.assertEqual(r.status_code,400)
            self.user.refresh_from_db();self.assertTrue(self.user.check_password(self.old))
            self.assertFalse(Operation.objects.exists())
        self.assertEqual(self.post(HTTP_X_CSRFTOKEN='').status_code,403)
        self.assertEqual(self.post(HTTP_X_STAFF_ACTOR=str(self.user.pk+1)).status_code,409)
        self.assertEqual(self.c.get('/staff/api/password/change/').status_code,405)
        self.assertEqual(Client().post('/staff/api/password/change/','{}',content_type='application/json').status_code,401)

    def test_changed_secret_same_uuid_conflicts_and_recovery_has_no_secrets(self):
        self.assertEqual(self.post().status_code,200)
        r=self.post(dict(self.data,new_password='Synthetic-Different!94'))
        self.assertEqual(r.status_code,409)
        detail=self.c.get('/staff/api/operations/'+self.data['operation_id']+'/')
        self.assertEqual(detail.status_code,200)
        self.assertEqual(detail.json()['data']['status'],'succeeded')
        self.assertEqual(detail.json()['data']['actor_id'],self.user.pk)
        self.user.refresh_from_db()
        for secret in [self.old,self.new,self.user.password]:
            self.assertNotIn(secret,detail.content.decode())
        self.assertEqual(detail.json()['data']['payload'],{'operation_id':self.data['operation_id']})

    def test_final_audit_failure_rolls_back_password_and_preserves_both_sessions_without_logs(self):
        import io, logging
        from unittest.mock import patch
        from apps.staff_console.models import Operation
        stream=io.StringIO();handler=logging.StreamHandler(stream);logger=logging.getLogger('django.request');logger.addHandler(handler)
        original=Operation.save
        def final_failure(operation,*args,**kwargs):
            if operation.status=='succeeded':raise RuntimeError(self.new)
            return original(operation,*args,**kwargs)
        try:
            with patch('apps.staff_console.models.Operation.save',new=final_failure):r=self.post()
            self.assertEqual(r.status_code,500)
            self.user.refresh_from_db();self.assertTrue(self.user.check_password(self.old))
            self.assertEqual(self.c.get('/staff/api/me/').status_code,200)
            self.assertEqual(self.other.get('/staff/api/me/').status_code,200)
            self.assertFalse(Operation.objects.exists())
            self.assertNotIn(self.new,stream.getvalue());self.assertNotIn(self.old,stream.getvalue())
            self.assertNotIn(self.new,r.content.decode())
        finally:logger.removeHandler(handler)

    def test_admin_reset_after_own_commit_is_not_absorbed_by_session_refresh(self):
        import uuid
        from unittest.mock import patch
        from apps.staff_console.audit import execute_operation
        from apps.staff_console.accounts import mutate_account
        admin=get_user_model().objects.create_superuser(username='reset-after-self')
        def operation_then_reset(**kwargs):
            result=execute_operation(**kwargs)
            if kwargs['action']!='account.change-password':return result
            mutate_account(admin,self.user.pk,'reset-password',{'operation_id':str(uuid.uuid4()),'password':'Synthetic-Admin-Reset!95'})
            return result
        with patch('apps.staff_console.accounts.execute_operation',side_effect=operation_then_reset):
            r=self.post()
        self.assertEqual(r.status_code,200)
        self.assertEqual(self.c.get('/staff/api/me/').status_code,401)
        self.assertEqual(self.other.get('/staff/api/me/').status_code,401)

class FreshGrantTests(TestCase):
    def test_demoted_stale_superuser_cannot_grant_missing_permission(self):
        import uuid
        from apps.staff_console.accounts import mutate_account
        from apps.staff_console.http import ConsoleError
        manager=get_user_model().objects.create_superuser(username='stale-superuser')
        StaffAccount.objects.create(user=manager,display_name='权限管理员',permissions=['staff_console.access_console','staff_console.manage_accounts'])
        target=get_user_model().objects.create_user(username='grant-target')
        account=StaffAccount.objects.create(user=target,display_name='目标',permissions=['staff_console.access_console'])
        get_user_model().objects.filter(pk=manager.pk).update(is_superuser=False,is_staff=False)
        manager._perm_cache={'staff_console.credit_boss'}
        with self.assertRaises(ConsoleError) as raised:
            mutate_account(manager,target.pk,'permissions',{'operation_id':str(uuid.uuid4()),'permissions':['staff_console.access_console','staff_console.credit_boss']})
        self.assertEqual(raised.exception.status,403)
        account.refresh_from_db();self.assertEqual(account.permissions,['staff_console.access_console'])
