import uuid
from django.test import TestCase
from django.contrib.auth import get_user_model
from apps.staff_console.models import StaffAccount

class AuditTests(TestCase):
    def setUp(self):
        self.u = get_user_model().objects.create_user(username='actor')
        StaffAccount.objects.create(user=self.u, display_name='原名', permissions=['staff_console.access_console'])
        self.key = str(uuid.uuid4())

    def call(self, callback, **kwargs):
        from apps.staff_console.audit import execute_operation
        params = dict(actor=self.u, operation_id=self.key, action='test',target_type='user',target_id=str(self.u.pk),payload={'x':1},reason='原因',callback=callback)
        params.update(kwargs)
        return execute_operation(**params)

    def test_callback_changes_and_success_audit_commit_together(self):
        from apps.staff_console.models import Operation
        def callback(op):
            get_user_model().objects.filter(pk=self.u.pk).update(first_name='changed')
            return {'before':{'name':''},'after':{'name':'changed'},'result':{'value':'1.0'}}
        op, replayed = self.call(callback)
        self.u.refresh_from_db()
        self.assertEqual(self.u.first_name,'changed')
        self.assertFalse(replayed)
        persisted = Operation.objects.get(pk=self.key)
        self.assertEqual(persisted.actor_id,self.u.pk)
        self.assertEqual(persisted.actor_name,'原名')
        self.assertEqual(persisted.status,'succeeded')
        self.assertEqual(persisted.result,{'value':'1.0'})
        self.assertEqual(persisted.before,{'name':''})

    def test_duplicate_original_result_no_callback_and_changed_params_or_actor_conflict(self):
        from apps.staff_console.http import ConsoleError
        calls=[]
        def callback(op):
            calls.append(op.pk)
            return {'before':{},'after':{},'result':{'calls':len(calls)}}
        original,_ = self.call(callback)
        replay,was_replay = self.call(callback)
        self.assertTrue(was_replay)
        self.assertEqual(replay.result,original.result)
        self.assertEqual(len(calls),1)
        with self.assertRaises(ConsoleError) as changed:
            self.call(callback,payload={'x':2})
        self.assertEqual(changed.exception.status,409)
        other = get_user_model().objects.create_user(username='other')
        StaffAccount.objects.create(user=other,display_name='另一个',permissions=['staff_console.access_console'])
        with self.assertRaises(ConsoleError):
            self.call(callback,actor=other)

    def test_callback_failure_rolls_back_business_and_audit(self):
        from apps.staff_console.models import Operation
        def callback(op):
            get_user_model().objects.filter(pk=self.u.pk).update(first_name='partial')
            raise RuntimeError('local failure')
        with self.assertRaises(RuntimeError):
            self.call(callback)
        self.u.refresh_from_db()
        self.assertEqual(self.u.first_name,'')
        self.assertFalse(Operation.objects.filter(pk=self.key).exists())

    def test_password_and_hash_fields_never_persist_in_audit(self):
        import json
        op,_ = self.call(lambda o: {'before':{},'after':{'password_hash':'credential-hash'},'result':{}},payload={'username':'safe','password':'super-secret','nested':{'token':'secret-token'}})
        self.assertNotIn('super-secret',json.dumps(op.payload))
        self.assertNotIn('secret-token',json.dumps(op.payload))
        self.assertNotIn('credential-hash',json.dumps(op.after))
        with self.assertRaises(Exception):
            self.call(lambda o: {},payload={'username':'safe','password':'different','nested':{'token':'secret-token'}})

    def test_invalid_uuid_and_revoked_actor_fail_before_callback(self):
        from apps.staff_console.http import ConsoleError
        with self.assertRaises(ConsoleError):
            self.call(lambda o: self.fail('must not execute'),operation_id=self.key.replace('-',''))
        StaffAccount.objects.filter(user=self.u).update(enabled=False)
        with self.assertRaises(ConsoleError):
            self.call(lambda o: self.fail('must not execute'))

    def test_success_history_is_immutable_even_with_raw_sql(self):
        from django.db import connection, transaction, DatabaseError
        from apps.staff_console.models import Operation
        op,_=self.call(lambda o:{'before':{},'after':{},'result':{'stable':True}})
        with self.assertRaises(DatabaseError), transaction.atomic():
            with connection.cursor() as c:
                c.execute('UPDATE staff_console_operation SET reason=%s WHERE id=%s',['tampered',str(op.pk)])
        op.refresh_from_db()
        self.assertEqual(op.reason,'原因')
        with self.assertRaises(DatabaseError), transaction.atomic():
            with connection.cursor() as c:
                c.execute('DELETE FROM staff_console_operation WHERE id=%s',[str(op.pk)])
        self.assertTrue(Operation.objects.filter(pk=op.pk).exists())

    def test_invalid_callback_result_rolls_back_business_and_operation(self):
        from apps.staff_console.http import ConsoleError
        from apps.staff_console.models import Operation
        def callback(op):
            get_user_model().objects.filter(pk=self.u.pk).update(first_name='bad-result')
            return {'result':{'only':'partial'}}
        with self.assertRaises(ConsoleError):self.call(callback)
        self.u.refresh_from_db();self.assertEqual(self.u.first_name,'')
        self.assertFalse(Operation.objects.filter(pk=self.key).exists())

    def test_retry_after_rollback_commits_once(self):
        from apps.staff_console.models import Operation
        def fail(op):
            get_user_model().objects.filter(pk=self.u.pk).update(first_name='failed')
            raise RuntimeError('failure')
        with self.assertRaises(RuntimeError):self.call(fail)
        op,replayed=self.call(lambda o:{'before':{},'after':{},'result':{'committed':True}})
        self.assertFalse(replayed)
        self.assertEqual(Operation.objects.filter(pk=self.key).count(),1)
        self.assertEqual(op.result,{'committed':True})
