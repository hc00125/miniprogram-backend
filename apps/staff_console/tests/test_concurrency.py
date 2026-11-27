import uuid, time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from django.test import TransactionTestCase
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from apps.staff_console.models import StaffAccount, Operation
from apps.staff_console.audit import execute_operation

class ConcurrentTests(TransactionTestCase):
    def test_same_uuid_competing_transactions_execute_once(self):
        u=get_user_model().objects.create_user(username='concurrent')
        StaffAccount.objects.create(user=u,display_name='并发',permissions=['staff_console.access_console'])
        key=str(uuid.uuid4()); calls=[]; barrier=Barrier(2); guard=Lock()
        def worker():
            close_old_connections()
            try:
                actor=get_user_model().objects.get(pk=u.pk)
                barrier.wait(timeout=10)
                def callback(op):
                    with guard: calls.append(str(op.pk))
                    time.sleep(.15)
                    get_user_model().objects.filter(pk=u.pk).update(first_name='once')
                    return {'before':{},'after':{'first_name':'once'},'result':{'ok':True}}
                op,replayed=execute_operation(actor=actor,operation_id=key,action='test',target_type='user',target_id=u.pk,payload={},reason='并发测试',callback=callback)
                return str(op.pk),replayed,op.result
            finally:
                connection.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(lambda _:worker(),range(2)))
        self.assertEqual(len(calls),1)
        self.assertEqual(sorted(r[1] for r in outcomes),[False,True])
        self.assertEqual(outcomes[0][2],outcomes[1][2])
        self.assertEqual(Operation.objects.filter(pk=key).count(),1)

    def test_same_uuid_different_actor_race_has_one_success_and_one_conflict(self):
        from apps.staff_console.http import ConsoleError
        users=[]
        for name in ['racer-one','racer-two']:
            u=get_user_model().objects.create_user(username=name)
            StaffAccount.objects.create(user=u,display_name=name,permissions=['staff_console.access_console'])
            users.append(u.pk)
        key=str(uuid.uuid4());barrier=Barrier(2);calls=[];guard=Lock()
        def worker(pk):
            close_old_connections()
            try:
                actor=get_user_model().objects.get(pk=pk);barrier.wait(timeout=10)
                def callback(op):
                    with guard:calls.append(op.actor_id)
                    time.sleep(.1)
                    return {'before':{},'after':{},'result':{'actor_id':op.actor_id}}
                try:
                    op,replayed=execute_operation(actor=actor,operation_id=key,action='test',target_type='shared',target_id='same',payload={},reason='竞争',callback=callback)
                    return 'success',op.actor_id
                except ConsoleError as exc:
                    return 'conflict',exc.status
            finally:connection.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(worker,users))
        self.assertEqual(sorted(x[0] for x in outcomes),['conflict','success'])
        self.assertEqual(next(x[1] for x in outcomes if x[0]=='conflict'),409)
        self.assertEqual(len(calls),1)
        self.assertEqual(Operation.objects.get(pk=key).actor_id,calls[0])
