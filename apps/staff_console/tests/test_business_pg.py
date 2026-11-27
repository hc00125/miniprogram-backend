"""Real PG, Session/CSRF, independent connections; mocks only barriers."""
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch
from django.test import TransactionTestCase, Client
from django.db import connections, connection, transaction
from django.contrib.auth.models import User
from apps.staff_console.models import StaffAccount, Operation
from apps.orders.models import Order, OrderPlayer
from apps.players.models import Player, PlayerApplication, PlayerProfileUpdateRequest
from . import test_business as fixtures

class BusinessPGTests(TransactionTestCase):
    player = fixtures.BusinessTests.player
    application = fixtures.BusinessTests.application
    order = fixtures.BusinessTests.order
    post = fixtures.BusinessTests.post
    dispatch_payload = fixtures.BusinessTests.dispatch_payload

    def setUp(self):
        fixtures.BusinessTests.setUp(self)
        self.cookies = self.login_cookies(self.actor)

    def login_cookies(self, actor):
        client=Client(enforce_csrf_checks=True)
        client.get('/staff/login/')
        response=client.post('/staff/login/',{'username':actor.username,'password':'safe-worker-password',
            'csrfmiddlewaretoken':client.cookies['csrftoken'].value})
        self.assertEqual(response.status_code,302)
        return {name:cookie.value for name,cookie in client.cookies.items()}

    def other_actor(self):
        actor=User.objects.create_user(username='pg-other-worker',password='safe-worker-password')
        StaffAccount.objects.create(user=actor,display_name='并发客服',permissions=self.account.permissions)
        return actor,self.login_cookies(actor)

    def worker(self,url,data,actor=None,cookies=None,barrier=None):
        connections.close_all()
        try:
            if barrier:
                barrier.wait(timeout=10)
            client=Client(enforce_csrf_checks=True)
            values=cookies or self.cookies
            for name,value in values.items():
                client.cookies[name]=value
            response=client.post(url,json.dumps(data),content_type='application/json',
                HTTP_X_STAFF_ACTOR=str((actor or self.actor).pk),HTTP_X_CSRFTOKEN=values['csrftoken'])
            return response.status_code,response.json()
        finally:
            connections.close_all()

    def race(self,url,data,second=None,other=None):
        barrier=Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            one=pool.submit(self.worker,url,data,barrier=barrier)
            two=pool.submit(self.worker,url,second or data,actor=other[0] if other else None,
                cookies=other[1] if other else None,barrier=barrier)
            return [one.result(timeout=20),two.result(timeout=20)]

    def test_dispatch_same_request_key_creates_exactly_one_order_receipt_and_audit(self):
        from apps.dispatch.models import DispatchReceipt,Customer
        data=self.dispatch_payload()
        results=self.race('/staff/api/dispatch/orders/',data)
        self.assertEqual(sorted(r[0] for r in results),[200,201],results)
        self.assertEqual(results[0][1],results[1][1])
        self.assertEqual((Order.objects.count(),DispatchReceipt.objects.count(),Customer.objects.count(),Operation.objects.count()),(1,1,1,1))

    def test_dispatch_cross_actor_same_request_key_one_success_one_conflict(self):
        data=self.dispatch_payload()
        results=self.race('/staff/api/dispatch/orders/',data,other=self.other_actor())
        self.assertEqual(sorted(r[0] for r in results),[201,409],results)
        self.assertEqual(Order.objects.count(),1)
        self.assertEqual(Operation.objects.count(),1)

    def test_application_different_uuids_second_review_cannot_change_terminal_fact(self):
        app=self.application()
        data={'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'并发通过'}
        second=dict(data,operation_id=str(uuid.uuid4()),decision='reject',reason='并发驳回')
        results=self.race('/staff/api/operations/applications/'+str(app.pk)+'/review/',data,second,other=self.other_actor())
        self.assertEqual(sorted(r[0] for r in results),[200,409],results)
        app.refresh_from_db()
        audit=Operation.objects.get()
        self.assertEqual((audit.after['status'],audit.actor_id),(app.status,app.reviewed_by_id))
        self.assertEqual(Player.objects.filter(user=app.user).count(),1 if app.status=='approved' else 0)

    def test_profile_different_uuids_second_review_cannot_publish_or_overwrite(self):
        player=self.player('pg-profile')
        update=PlayerProfileUpdateRequest.objects.create(player=player,bio='并发审核资料')
        data={'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'并发通过'}
        results=self.race('/staff/api/operations/profile-updates/'+str(update.pk)+'/review/',data,
            dict(data,operation_id=str(uuid.uuid4()),decision='reject',reason='并发驳回'),other=self.other_actor())
        self.assertEqual(sorted(r[0] for r in results),[200,409],results)
        update.refresh_from_db();player.refresh_from_db()
        self.assertEqual(player.bio,'并发审核资料' if update.status=='approved' else '')
        self.assertEqual(Operation.objects.count(),1)

    def test_replace_different_uuids_same_outgoing_only_one_history_change(self):
        order,member=self.order()
        another=self.player('pg-another-incoming')
        data={'operation_id':str(uuid.uuid4()),'outgoing_member_id':member.pk,'incoming_player_id':self.incoming.pk,'reason':'并发换人'}
        results=self.race('/staff/api/operations/orders/'+order.order_no+'/replace/',data,
            dict(data,operation_id=str(uuid.uuid4()),incoming_player_id=another.pk),other=self.other_actor())
        self.assertEqual(sorted(r[0] for r in results),[200,400],results)
        self.assertEqual(order.staff_roster_changes.count(),1)
        self.assertEqual(OrderPlayer.all_objects.filter(order=order).count(),2)
        self.assertEqual(Operation.objects.count(),1)

    def waiting_revocation(self, disable=False, business='application'):
        app=self.application()
        key=uuid.uuid4()
        data={'operation_id':str(key),'decision':'approve','reason':'等待期间撤权'}
        url='/staff/api/operations/applications/'+str(app.pk)+'/review/'
        if business == 'dispatch':
            data=self.dispatch_payload();data['request_key']=str(key)
            url='/staff/api/dispatch/orders/'
        elif business == 'replace':
            order,member=self.order()
            data={'operation_id':str(key),'outgoing_member_id':member.pk,'incoming_player_id':self.incoming.pk,'reason':'等待期间撤权'}
            url='/staff/api/operations/orders/'+order.order_no+'/replace/'
        from apps.staff_console import business_views
        original=business_views.execute_operation
        entered=Event()
        def observed(**kwargs):
            entered.set()
            return original(**kwargs)
        with patch.object(business_views,'execute_operation',side_effect=observed),ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_advisory_xact_lock(%s)',[int.from_bytes(key.bytes[:8],'big',signed=True)])
                future=pool.submit(self.worker,url,data)
                self.assertTrue(entered.wait(10),'请求未通过decorator进入原UUID锁')
                if disable:
                    StaffAccount.objects.filter(pk=self.account.pk).update(enabled=False)
                else:
                    StaffAccount.objects.filter(pk=self.account.pk).update(permissions=[fixtures.ACCESS])
            result=future.result(timeout=20)
        self.assertEqual(result[0],403,result)
        app.refresh_from_db()
        self.assertEqual(app.status,'pending')
        self.assertFalse(Player.objects.filter(user=app.user).exists())
        self.assertFalse(Operation.objects.exists())

    def test_uuid_waiting_replay_rechecks_revoked_specific_permission(self):
        app=self.application()
        key=uuid.uuid4()
        data={'operation_id':str(key),'decision':'approve','reason':'重复原操作撤权'}
        url='/staff/api/operations/applications/'+str(app.pk)+'/review/'
        self.assertEqual(self.post(url,data).status_code,200)
        from apps.staff_console import business_views
        original=business_views.execute_operation
        entered=Event()
        def observed(**kwargs):
            entered.set()
            return original(**kwargs)
        with patch.object(business_views,'execute_operation',side_effect=observed),ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_advisory_xact_lock(%s)',[int.from_bytes(key.bytes[:8],'big',signed=True)])
                future=pool.submit(self.worker,url,data)
                self.assertTrue(entered.wait(10))
                StaffAccount.objects.filter(pk=self.account.pk).update(permissions=[fixtures.ACCESS])
            result=future.result(timeout=20)
        self.assertEqual(result[0],403,result)
        self.assertEqual(Operation.objects.count(),1)
        app.refresh_from_db()
        self.assertEqual(app.status,'approved')

    def test_dispatch_uuid_waiting_permission_revoked_cannot_create_order(self):
        self.waiting_revocation(business='dispatch')
        self.assertFalse(Order.objects.exists())

    def test_replace_uuid_waiting_permission_revoked_cannot_change_roster(self):
        self.waiting_revocation(business='replace')
        self.assertEqual(OrderPlayer.all_objects.count(),1)
        from apps.orders.staff_roster_models import StaffRosterChange
        self.assertFalse(StaffRosterChange.objects.exists())

    def test_uuid_waiting_permission_revoked_callback_rechecks_current_grant(self):
        self.waiting_revocation()

    def test_uuid_waiting_staff_disabled_request_cannot_execute(self):
        self.waiting_revocation(disable=True)
