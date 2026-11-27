import uuid, json
from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from apps.staff_console.models import StaffAccount, Operation

class AccountTests(TestCase):
    def setUp(self):
        self.admin=get_user_model().objects.create_superuser(username='admin',password='local-pass')
        self.c=Client(); self.c.force_login(self.admin); self.c.defaults['HTTP_X_STAFF_ACTOR']=str(self.admin.pk)

    def create(self, **kwargs):
        data={'operation_id':str(uuid.uuid4()),'username':'newworker','display_name':'新客服','password':'S3cur3-test-credential!','enabled':True,'permissions':['staff_console.access_console']}
        data.update(kwargs)
        return self.c.post('/staff/api/accounts/',json.dumps(data),content_type='application/json'),data

    def test_admin_create_private_password_normal_staff_and_replay(self):
        response,data=self.create()
        self.assertEqual(response.status_code,201)
        user=get_user_model().objects.get(username='newworker')
        self.assertTrue(user.check_password(data['password']))
        self.assertFalse(user.is_staff); self.assertFalse(user.is_superuser)
        self.assertEqual(StaffAccount.objects.get(user=user).display_name,'新客服')
        self.assertNotIn(data['password'],response.content.decode())
        self.assertNotIn(data['password'],str(list(Operation.objects.values())))
        replay=self.c.post('/staff/api/accounts/',json.dumps(data),content_type='application/json')
        self.assertEqual(replay.status_code,200)
        self.assertTrue(replay.json()['data']['replayed'])
        self.assertEqual(get_user_model().objects.filter(username='newworker').count(),1)
        me=Client();me.force_login(user)
        self.assertEqual(me.get('/staff/api/me/').json()['data'],{'id':user.pk,'display_name':'新客服','permissions':['staff_console.access_console']})
        self.assertEqual(me.get('/staff/api/accounts/').status_code,403)

    def mutate(self,user_id,kind,**kwargs):
        data={'operation_id':str(uuid.uuid4()),**kwargs}
        return self.c.post(f'/staff/api/accounts/{user_id}/{kind}/',json.dumps(data),content_type='application/json')

    def test_permissions_status_and_password_reset_revoke_existing_session(self):
        response,data=self.create()
        user=get_user_model().objects.get(username='newworker')
        worker=Client();worker.force_login(user)
        self.assertEqual(worker.get('/staff/api/me/').status_code,200)
        r=self.mutate(user.pk,'permissions',permissions=['staff_console.access_console','staff_console.credit_boss'])
        self.assertEqual(r.status_code,200)
        self.assertIn('staff_console.credit_boss',worker.get('/staff/api/me/').json()['data']['permissions'])
        self.assertEqual(self.mutate(user.pk,'status',enabled=False).status_code,200)
        self.assertEqual(worker.get('/staff/api/me/').status_code,403)
        self.assertEqual(self.mutate(user.pk,'status',enabled=True).status_code,200)
        self.assertEqual(self.mutate(user.pk,'reset-password',password='N3w-Strong-Secret!').status_code,200)
        user.refresh_from_db();self.assertTrue(user.check_password('N3w-Strong-Secret!'))
        self.assertEqual(worker.get('/staff/api/me/').status_code,401)
        self.assertNotIn('N3w-Strong-Secret!',str(list(Operation.objects.values())))

    def test_non_superuser_cannot_self_elevate_grant_missing_or_modify_superuser(self):
        manager=get_user_model().objects.create_user(username='manager')
        StaffAccount.objects.create(user=manager,display_name='管理员',permissions=['staff_console.access_console','staff_console.manage_accounts'])
        self.c.force_login(manager); self.c.defaults['HTTP_X_STAFF_ACTOR']=str(manager.pk)
        r,_=self.create(permissions=['staff_console.access_console','staff_console.credit_boss'])
        self.assertEqual(r.status_code,403)
        self.assertEqual(self.mutate(manager.pk,'permissions',permissions=['staff_console.access_console','staff_console.manage_accounts']).status_code,403)
        self.assertEqual(self.mutate(self.admin.pk,'status',enabled=False).status_code,403)
        self.admin.refresh_from_db();self.assertTrue(self.admin.is_active)

    def test_invalid_permission_boolean_and_password_inputs_leave_no_user_or_audit(self):
        for values in [dict(permissions=['staff_console.unknown']),dict(enabled='true'),dict(password='short')]:
            response,_=self.create(**values)
            self.assertEqual(response.status_code,400)
        self.assertFalse(get_user_model().objects.filter(username='newworker').exists())
        self.assertFalse(Operation.objects.exists())

    def test_account_writes_use_real_csrf_and_password_change_conflicts_without_leak(self):
        from apps.staff_console.tests.test_auth import TEMPLATES
        from django.test import override_settings
        c=Client(enforce_csrf_checks=True);c.force_login(self.admin); c.defaults['HTTP_X_STAFF_ACTOR']=str(self.admin.pk)
        data={'operation_id':str(uuid.uuid4()),'username':'csrfworker','display_name':'安全客服','password':'First-Strong-Secret!','permissions':['staff_console.access_console']}
        self.assertEqual(c.post('/staff/api/accounts/',json.dumps(data),content_type='application/json').status_code,403)
        with override_settings(TEMPLATES=TEMPLATES):c.get('/staff/login/')
        token=c.cookies['csrftoken'].value
        r=c.post('/staff/api/accounts/',json.dumps(data),content_type='application/json',HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code,201)
        data['password']='Changed-Strong-Secret!'
        conflict=c.post('/staff/api/accounts/',json.dumps(data),content_type='application/json',HTTP_X_CSRFTOKEN=token)
        self.assertEqual(conflict.status_code,409)
        self.assertNotIn(data['password'],conflict.content.decode())
        user=get_user_model().objects.get(username='csrfworker')
        self.assertTrue(user.check_password('First-Strong-Secret!'))

    def test_password_reset_same_uuid_replays_without_hashing_again_and_changed_password_conflicts(self):
        self.create()
        user=get_user_model().objects.get(username='newworker')
        data={'operation_id':str(uuid.uuid4()),'password':'Reset-Strong-Secret!'}
        url=f'/staff/api/accounts/{user.pk}/reset-password/'
        first=self.c.post(url,json.dumps(data),content_type='application/json')
        self.assertEqual(first.status_code,200)
        user.refresh_from_db();original_hash=user.password
        replay=self.c.post(url,json.dumps(data),content_type='application/json')
        user.refresh_from_db()
        self.assertTrue(replay.json()['data']['replayed'])
        self.assertEqual(original_hash,user.password)
        data['password']='Other-Strong-Secret!'
        self.assertEqual(self.c.post(url,json.dumps(data),content_type='application/json').status_code,409)

    def test_account_audit_failure_rolls_back_new_user(self):
        from unittest.mock import patch
        original=Operation.save
        def fail_final_save(operation,*args,**kwargs):
            if operation.status=='succeeded':
                raise RuntimeError('local final audit failure')
            return original(operation,*args,**kwargs)
        with patch('apps.staff_console.models.Operation.save',new=fail_final_save):
            r,_=self.create()
        self.assertEqual(r.status_code,500)
        self.assertFalse(get_user_model().objects.filter(username='newworker').exists())
        self.assertFalse(Operation.objects.exists())

    def test_synthetic_password_is_not_emitted_to_runtime_logs_on_failure(self):
        import io, logging
        from unittest.mock import patch
        stream=io.StringIO();handler=logging.StreamHandler(stream);logger=logging.getLogger('django.request')
        logger.addHandler(handler)
        secret='Synthetic-Password-No-Logging!'
        try:
            with patch('apps.staff_console.models.Operation.save',side_effect=RuntimeError(secret)):
                response,_=self.create(password=secret)
            self.assertEqual(response.status_code,500)
            self.assertNotIn(secret,stream.getvalue())
            self.assertNotIn(secret,response.content.decode())
        finally:logger.removeHandler(handler)
