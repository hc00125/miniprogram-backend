"""Actual independent PG connections; never infer a wait from a sleep."""
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from django.test import TransactionTestCase,Client
from django.db import connection,transaction,close_old_connections
from apps.dispatch.tests.test_custom import CustomFixture,PREFIX
from apps.orders.models import Order
from apps.staff_console.models import Operation,StaffAccount

class CustomConcurrencyTests(CustomFixture,TransactionTestCase):
    def worker(self,client,raw,pids,started,unbounded=False):
        close_old_connections()
        try:
            with connection.cursor() as c:
                if unbounded:c.execute("SET lock_timeout='0'")
                c.execute('SELECT pg_backend_pid()');pids.append(c.fetchone()[0])
            started.set()
            r=self.post(PREFIX+'orders/',raw,client=client)
            return r.status_code,r.json()
        finally:connection.close()
    def prepared_client(self):
        client=Client();client.force_login(self.actor);return client
    def wait_lock(self,pid,kind=None):
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            with connection.cursor() as c:
                c.execute('SELECT locktype,mode,granted FROM pg_locks WHERE pid=%s AND NOT granted',[pid]);rows=c.fetchall()
            if rows and (not kind or any(row[0]==kind for row in rows)):
                print('CUSTOM_LOCK_EVIDENCE',json.dumps({'test':self.id(),'pid':pid,'locks':rows}),flush=True)
                return rows
            time.sleep(.01)
        self.fail('Expected an actual ungranted PostgreSQL lock')
    def test_uuid_wait_rechecks_module_and_dispatch_permissions_even_successful_replay(self):
        for replay in (False,True):
            for removed in ('dispatch.use_console','staff_console.access_console'):
                self.account.permissions=['staff_console.access_console','dispatch.use_console'];self.account.save(update_fields=['permissions'])
                raw,q=self.quoted()
                if replay:self.assertEqual(self.post(PREFIX+'orders/',raw).status_code,201)
                count=Order.objects.count();key=uuid.UUID(raw['request_key']);client=self.prepared_client();pids=[];started=Event()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    with transaction.atomic():
                        with connection.cursor() as c:c.execute('SELECT pg_advisory_xact_lock(%s)',[int.from_bytes(key.bytes[:8],'big',signed=True)])
                        future=pool.submit(self.worker,client,raw,pids,started)
                        self.assertTrue(started.wait(5));self.wait_lock(pids[0],'advisory')
                        StaffAccount.objects.filter(pk=self.account.pk).update(permissions=[p for p in self.account.permissions if p!=removed])
                    result=future.result(timeout=5)
                self.assertEqual(result[0],403,result);self.assertEqual(Order.objects.count(),count)
                self.assertEqual(Operation.objects.filter(pk=key).exists(),replay)
    def test_last_target_restriction_during_observed_player_lock_rejects_whole_roster(self):
        from apps.players.models import Player
        ps=[self.player('locked-target-'+str(i)) for i in range(3)]
        raw,q=self.quoted(self.payload(fulfillment_mode='targeted',required_players=3,required_player_types=[],target_player_ids=[p.pk for p in ps]))
        pids=[];started=Event();client=self.prepared_client()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                Player.objects.select_for_update().get(pk=ps[-1].pk)
                future=pool.submit(self.worker,client,raw,pids,started)
                self.assertTrue(started.wait(5));self.wait_lock(pids[0])
                Player.objects.filter(pk=ps[-1].pk).update(can_be_designated=False)
            result=future.result(timeout=5)
        self.assertEqual(result[0],400,result)
        self.assertFalse(Order.objects.exists());self.assertFalse(Operation.objects.filter(pk=raw['request_key']).exists())
    def test_uncommitted_get_404_same_key_wait_then_single_strong_receipt(self):
        from unittest.mock import patch
        from apps.dispatch.models import DispatchReceipt
        raw,q=self.quoted();entered=Event();release=Event();original_save=Operation.save
        def held(instance,*args,**kwargs):
            if str(instance.pk)==raw['request_key'] and instance.status=='succeeded':
                entered.set();self.assertTrue(release.wait(5))
            return original_save(instance,*args,**kwargs)
        one=self.prepared_client();two=self.prepared_client();pids1=[];pids2=[];e1=Event();e2=Event()
        with patch.object(Operation,'save',autospec=True,side_effect=held),ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(self.worker,one,raw,pids1,e1)
            try:
                self.assertTrue(entered.wait(5))
                missing=self.client.get(PREFIX+'submissions/'+raw['request_key']+'/');self.assertEqual(missing.status_code,404)
                second=pool.submit(self.worker,two,raw,pids2,e2)
                self.assertTrue(e2.wait(5));self.wait_lock(pids2[0],'advisory')
            finally:release.set()
            a=first.result(timeout=5);b=second.result(timeout=5)
        self.assertEqual((a[0],b[0]),(201,200));self.assertEqual(a[1],b[1])
        self.assertEqual((Order.objects.count(),DispatchReceipt.objects.count()),(1,1))
        self.assertEqual(self.client.get(PREFIX+'submissions/'+raw['request_key']+'/').json(),a[1])

    def test_public_grab_wait_revalidates_player_permission_under_order_lock(self):
        from rest_framework.test import APIClient
        from apps.players.models import Player
        order,raw,q,dto=self.created();p=self.player('public-wait-revoked');pc=APIClient();pc.force_authenticate(p.user)
        pids=[];started=Event()
        def grab():
            close_old_connections()
            try:
                with connection.cursor() as c:c.execute('SELECT pg_backend_pid()');pids.append(c.fetchone()[0])
                started.set();r=pc.post('/api/player/grab',{'order_no':order.order_no},format='json');return r.status_code,r.json()
            finally:connection.close()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                Order.objects.select_for_update().get(pk=order.pk)
                future=pool.submit(grab);self.assertTrue(started.wait(5));self.wait_lock(pids[0])
                Player.objects.filter(pk=p.pk).update(can_accept_orders=False)
            result=future.result(timeout=5)
        self.assertIn(result[0],(400,403),result);self.assertFalse(order.order_players.exists())

    def test_uuid_wait_has_local_budget_and_preserves_original_key(self):
        raw,q=self.quoted();key=uuid.UUID(raw['request_key']);client=self.prepared_client();pids=[];started=Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                with connection.cursor() as c:c.execute('SELECT pg_advisory_xact_lock(%s)',[int.from_bytes(key.bytes[:8],'big',signed=True)])
                future=pool.submit(self.worker,client,raw,pids,started,True)
                self.assertTrue(started.wait(5));self.wait_lock(pids[0],'advisory')
                deadline=time.monotonic()+3
                while not future.done() and time.monotonic()<deadline:time.sleep(.01)
                bounded=future.done()
            result=future.result(timeout=5)
        self.assertTrue(bounded,'New custom writer inherited an unbounded connection lock timeout')
        self.assertEqual(result[0],409,result)
        self.assertFalse(Order.objects.exists());self.assertFalse(Operation.objects.filter(pk=key).exists())
        response=self.post(PREFIX+'orders/',raw);self.assertEqual(response.status_code,201,response.content)
        self.assertEqual(self.client.get(PREFIX+'submissions/'+str(key)+'/').json(),response.json())
