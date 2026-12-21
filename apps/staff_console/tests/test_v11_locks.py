import time, uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Barrier
from django.test import TransactionTestCase
from django.contrib.auth import get_user_model
from django.db import connection, transaction, close_old_connections
from apps.staff_console.models import StaffAccount, Operation
from apps.staff_console.audit import execute_operation
from apps.staff_console.accounts import mutate_account
from apps.staff_console.http import ConsoleError

ACTIONS={
    'finance.credit_boss':'staff_console.credit_boss',
    'finance.debit_boss':'staff_console.debit_boss',
    'finance.fine_player':'staff_console.fine_player',
    'operations.review_applications':'staff_console.review_applications',
    'operations.review_updates':'staff_console.review_updates',
    'operations.replace_roster':'staff_console.replace_roster',
    'dispatch.create_order':'dispatch.use_console',
    'dispatch.create_customer':'dispatch.use_console',
    'account.create':'staff_console.manage_accounts',
    'account.permissions':'staff_console.manage_accounts',
    'account.status':'staff_console.manage_accounts',
    'account.reset-password':'staff_console.manage_accounts',
}

class AuthorizationLockTests(TransactionTestCase):
    def make_user(self,name,permissions):
        user=get_user_model().objects.create_user(username=name)
        StaffAccount.objects.create(user=user,display_name=name,permissions=['staff_console.access_console',*permissions])
        return user

    def wait_blocked(self,pid,event):
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            with connection.cursor() as c:
                c.execute('SELECT wait_event_type,wait_event FROM pg_stat_activity WHERE pid=%s',[pid])
                row=c.fetchone()
            if row and row[0]=='Lock' and (event is None or row[1].lower()==event.lower()):return
            time.sleep(.01)
        self.fail('worker did not reach PostgreSQL lock wait')

    def pending_operation(self, actor, key, action, calls, started, pid):
        close_old_connections()
        try:
            actor=get_user_model().objects.get(pk=actor.pk)
            actor._perm_cache=set(ACTIONS.values())
            with connection.cursor() as c:
                c.execute('SELECT pg_backend_pid()');pid.append(c.fetchone()[0])
            started.set()
            def callback(op):
                calls.append(op.actor_id)
                return {'before':{},'after':{},'result':{'done':True}}
            try:
                execute_operation(actor=actor,operation_id=key,action=action,target_type='probe',target_id='isolated',payload={},reason='隔离锁竞争',callback=callback)
                return 200
            except ConsoleError as exc:return exc.status
        finally:connection.close()

    def test_uuid_wait_then_specific_permission_revoke_rejects_all_frozen_actions(self):
        admin=get_user_model().objects.create_superuser(username='revoke-admin')
        actor=self.make_user('waiting-worker',list(set(ACTIONS.values())))
        with ThreadPoolExecutor(max_workers=1) as pool:
            for action,permission in ACTIONS.items():
                with self.subTest(action=action):
                    StaffAccount.objects.filter(user=actor).update(permissions=['staff_console.access_console',permission])
                    key=uuid.uuid4();calls=[];started=Event();pid=[]
                    with transaction.atomic():
                        with connection.cursor() as c:c.execute('SELECT pg_advisory_xact_lock(%s)',[int.from_bytes(key.bytes[:8],'big',signed=True)])
                        future=pool.submit(self.pending_operation,actor,key,action,calls,started,pid)
                        self.assertTrue(started.wait(10));self.wait_blocked(pid[0],'advisory')
                        mutate_account(admin,actor.pk,'permissions',{'operation_id':str(uuid.uuid4()),'permissions':['staff_console.access_console']})
                    self.assertEqual(future.result(timeout=10),403)
                    self.assertEqual(calls,[])
                    self.assertFalse(Operation.objects.filter(pk=key).exists())

    def test_actor_row_wait_then_revocation_does_not_run_callback(self):
        actor=self.make_user('row-waiter',['staff_console.credit_boss'])
        calls=[];started=Event();pid=[];key=uuid.uuid4()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=actor.pk)
                future=pool.submit(self.pending_operation,actor,key,'finance.credit_boss',calls,started,pid)
                self.assertTrue(started.wait(10))
                # Before the fix this future completes while the actor row is locked.
                deadline=time.monotonic()+2
                while not future.done() and time.monotonic()<deadline:
                    with connection.cursor() as c:
                        c.execute('SELECT wait_event_type FROM pg_stat_activity WHERE pid=%s',[pid[0]])
                        row=c.fetchone()
                    if row and row[0]=='Lock':break
                    time.sleep(.01)
                StaffAccount.objects.filter(user=actor).update(permissions=['staff_console.access_console'])
            self.assertEqual(future.result(timeout=10),403)
        self.assertEqual(calls,[])

    def test_uuid_wait_then_disable_user_or_staff_rejects_callback(self):
        admin=get_user_model().objects.create_superuser(username='disable-admin')
        for mode in ['staff','user']:
            actor=self.make_user('disable-'+mode,['staff_console.credit_boss'])
            calls=[];started=Event();pid=[];key=uuid.uuid4()
            with ThreadPoolExecutor(max_workers=1) as pool:
                with transaction.atomic():
                    with connection.cursor() as c:c.execute('SELECT pg_advisory_xact_lock(%s)',[int.from_bytes(key.bytes[:8],'big',signed=True)])
                    future=pool.submit(self.pending_operation,actor,key,'finance.credit_boss',calls,started,pid)
                    self.assertTrue(started.wait(10));self.wait_blocked(pid[0],'advisory')
                    if mode=='staff':mutate_account(admin,actor.pk,'status',{'operation_id':str(uuid.uuid4()),'enabled':False})
                    else:get_user_model().objects.filter(pk=actor.pk).update(is_active=False)
                self.assertEqual(future.result(timeout=10),403)
            self.assertEqual(calls,[])

    def test_two_managers_disabling_each_other_finish_without_deadlock(self):
        users=[self.make_user('cross-manager-'+str(i),['staff_console.manage_accounts']) for i in range(2)]
        barrier=Barrier(2)
        def worker(index):
            close_old_connections()
            try:
                with connection.cursor() as c:c.execute("SET lock_timeout='5s'; SET statement_timeout='8s'")
                actor=get_user_model().objects.get(pk=users[index].pk)
                barrier.wait(timeout=10)
                try:
                    mutate_account(actor,users[1-index].pk,'status',{'operation_id':str(uuid.uuid4()),'enabled':False})
                    return 200
                except ConsoleError as exc:return exc.status
            finally:connection.close()
        with ThreadPoolExecutor(max_workers=2) as pool:outcomes=list(pool.map(worker,range(2)))
        self.assertEqual(sorted(outcomes),[200,403])
        self.assertEqual(StaffAccount.objects.filter(user_id__in=[u.pk for u in users],enabled=False).count(),1)

    def test_grant_permission_revoked_during_uuid_wait_is_revalidated_in_callback(self):
        admin=get_user_model().objects.create_superuser(username='grant-race-admin')
        actor=self.make_user('grant-race-manager',['staff_console.manage_accounts','staff_console.credit_boss'])
        target=self.make_user('grant-race-target',[])
        key=uuid.uuid4();started=Event();pid=[]
        def worker():
            close_old_connections()
            try:
                current=get_user_model().objects.get(pk=actor.pk)
                with connection.cursor() as c:c.execute('SELECT pg_backend_pid()');pid.append(c.fetchone()[0])
                started.set()
                try:
                    mutate_account(current,target.pk,'permissions',{'operation_id':str(key),'permissions':['staff_console.access_console','staff_console.credit_boss']})
                    return 200
                except ConsoleError as exc:return exc.status
            finally:connection.close()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                with connection.cursor() as c:c.execute('SELECT pg_advisory_xact_lock(%s)',[int.from_bytes(key.bytes[:8],'big',signed=True)])
                future=pool.submit(worker);self.assertTrue(started.wait(10));self.wait_blocked(pid[0],'advisory')
                mutate_account(admin,actor.pk,'permissions',{'operation_id':str(uuid.uuid4()),'permissions':['staff_console.access_console','staff_console.manage_accounts']})
            self.assertEqual(future.result(timeout=10),403)
        self.assertEqual(StaffAccount.objects.get(user=target).permissions,['staff_console.access_console'])
        self.assertFalse(Operation.objects.filter(pk=key).exists())

    def test_target_promoted_to_superuser_during_uuid_wait_remains_protected(self):
        actor=self.make_user('promotion-manager',['staff_console.manage_accounts'])
        target=self.make_user('promotion-target',[])
        key=uuid.uuid4();started=Event();pid=[]
        def worker():
            close_old_connections()
            try:
                current=get_user_model().objects.get(pk=actor.pk)
                with connection.cursor() as c:c.execute('SELECT pg_backend_pid()');pid.append(c.fetchone()[0])
                started.set()
                try:
                    mutate_account(current,target.pk,'status',{'operation_id':str(key),'enabled':False})
                    return 200
                except ConsoleError as exc:return exc.status
            finally:connection.close()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                with connection.cursor() as c:c.execute('SELECT pg_advisory_xact_lock(%s)',[int.from_bytes(key.bytes[:8],'big',signed=True)])
                future=pool.submit(worker);self.assertTrue(started.wait(10));self.wait_blocked(pid[0],'advisory')
                get_user_model().objects.filter(pk=target.pk).update(is_superuser=True)
            self.assertEqual(future.result(timeout=10),403)
        self.assertTrue(StaffAccount.objects.get(user=target).enabled)

    def test_revoker_waits_for_locked_callback_then_blocks_future_operations(self):
        admin=get_user_model().objects.create_superuser(username='serial-revoke-admin')
        actor=self.make_user('serial-worker',['staff_console.credit_boss'])
        entered=Event();release=Event();started=Event();pid=[];calls=[]
        def operation():
            close_old_connections()
            try:
                current=get_user_model().objects.get(pk=actor.pk)
                def callback(op):
                    entered.set();self.assertTrue(release.wait(10));calls.append(op.actor_id)
                    return {'before':{},'after':{},'result':{'done':True}}
                execute_operation(actor=current,operation_id=uuid.uuid4(),action='finance.credit_boss',target_type='probe',target_id='isolated',payload={},reason='串行竞争',callback=callback)
            finally:connection.close()
        def revoke():
            close_old_connections()
            try:
                current=get_user_model().objects.get(pk=admin.pk)
                with connection.cursor() as c:c.execute('SELECT pg_backend_pid()');pid.append(c.fetchone()[0])
                started.set()
                mutate_account(current,actor.pk,'status',{'operation_id':str(uuid.uuid4()),'enabled':False})
            finally:connection.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            op=pool.submit(operation);self.assertTrue(entered.wait(10));rev=pool.submit(revoke)
            try:
                self.assertTrue(started.wait(10));self.wait_blocked(pid[0],None);self.assertFalse(rev.done())
            finally:release.set()
            op.result(timeout=10);rev.result(timeout=10)
        self.assertEqual(calls,[actor.pk])
        with self.assertRaises(ConsoleError) as raised:
            execute_operation(actor=actor,operation_id=uuid.uuid4(),action='finance.credit_boss',target_type='probe',target_id='isolated',payload={},reason='停用之后',callback=lambda op:self.fail('must not execute'))
        self.assertEqual(raised.exception.status,403)

    def test_custom_test_action_keeps_access_semantics_unknown_business_action_rejected(self):
        actor=self.make_user('custom-action',[]);calls=[]
        def callback(op):calls.append(op.action);return {'before':{},'after':{},'result':{}}
        execute_operation(actor=actor,operation_id=uuid.uuid4(),action='test.custom',target_type='probe',target_id='isolated',payload={},reason='自定义非敏感测试',callback=callback)
        with self.assertRaises(ConsoleError) as raised:
            execute_operation(actor=actor,operation_id=uuid.uuid4(),action='finance.unknown',target_type='probe',target_id='isolated',payload={},reason='未知财务动作',callback=callback)
        self.assertEqual(raised.exception.status,400)
        self.assertEqual(calls,['test.custom'])
