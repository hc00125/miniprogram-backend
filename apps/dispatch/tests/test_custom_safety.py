"""Atomic failures and approved contract boundaries (real ORM/PG)."""
import copy
import uuid
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase,Client,TransactionTestCase
from django.contrib.auth.models import User
from apps.dispatch.tests.test_custom import CustomFixture,PREFIX
from apps.dispatch.models import Customer,DispatchReceipt
from apps.orders.models import Order,OrderItem,OrderDesignation,OrderPlayer
from apps.staff_console.models import Operation
from apps.earnings.models import PlayerEarning,PlayerWallet,WalletLedger

class CustomSafetyTests(CustomFixture,TestCase):
    def test_final_audit_or_receipt_failure_rolls_back_customer_order_item_invites_and_carrier(self):
        from apps.accounts.models import ClientProfile
        from apps.catalog.models import Package
        boss=User.objects.create_user(username='fault-new-boss')
        ClientProfile.objects.create(user=boss,nickname='故障新老板',openid='synthetic-fault-boss')
        ps=[self.player('fault-target-'+str(i)) for i in range(3)]
        raw,q=self.quoted(self.payload(customer_ref='user:'+str(boss.pk),fulfillment_mode='targeted',required_players=3,required_player_types=[],target_player_ids=[p.pk for p in ps]))
        save=Operation.save
        def final(instance,*args,**kwargs):
            if instance.status=='succeeded':raise RuntimeError('synthetic final audit failure')
            return save(instance,*args,**kwargs)
        for model,handler in ((Operation,final),(DispatchReceipt,RuntimeError('synthetic receipt failure'))):
            with patch.object(model,'save',autospec=True,side_effect=handler):response=self.post(PREFIX+'orders/',raw)
            self.assertEqual(response.status_code,500,response.content)
            for m in (Order,OrderItem,OrderDesignation,DispatchReceipt,Operation,PlayerEarning,WalletLedger):self.assertFalse(m.objects.exists(),m.__name__)
            self.assertFalse(Customer.objects.filter(user=boss).exists())
            self.assertFalse(Package.objects.filter(selling_mode='staff_custom_internal').exists())
        self.assertEqual(self.post(PREFIX+'orders/',raw).status_code,201)
    def test_later_real_ledger_failure_rolls_back_all_wages_and_last_completion(self):
        from apps.orders.services import grab_order,start_timer,complete_order
        from apps.earnings import settlements
        order,raw,q,dto=self.created(self.payload(commission_rate='16.00'))
        ps=[self.player('ledger-fault-'+str(i)) for i in range(2)]
        for p in ps:grab_order(order.order_no,p,p.user)
        start_timer(order,ps[0],ps[0].user);complete_order(order,ps[0],ps[0].user)
        writer=settlements.write_ledger;calls=[]
        def later(*args,**kwargs):
            calls.append(1)
            if len(calls)==2:raise RuntimeError('synthetic later ledger failure')
            return writer(*args,**kwargs)
        with patch.object(settlements,'write_ledger',side_effect=later),self.assertRaises(RuntimeError):complete_order(order,ps[1],ps[1].user)
        self.assertEqual(len(calls),2)
        order.refresh_from_db();self.assertEqual(order.status,Order.STATUS_IN_PROGRESS)
        self.assertEqual(order.order_players.get(player=ps[1]).status,'已接单')
        self.assertFalse(PlayerEarning.objects.exists());self.assertFalse(WalletLedger.objects.exists())
        self.assertTrue(all(w.pending_balance==0 and w.available_balance==0 for w in PlayerWallet.objects.all()))
        complete_order(order,ps[1],ps[1].user)
        self.assertEqual(order.player_earnings.count(),2)
        self.assertEqual(sum(e.net_amount for e in order.player_earnings.all()),Decimal(q['settlement_preview']['net_fish']))
    def test_complete_input_binding_rejects_old_quotes_and_preserves_original_payload(self):
        raw,q=self.quoted()
        other=Customer.objects.create(nickname=self.customer.nickname,created_by=self.actor)
        changes=[{'customer_ref':'customer:'+str(other.pk)},{'service_content':'另一份服务'},{'service_name':'另一个名称'},{'hours':3},{'unit_price_yuan':'50.02'},{'commission_rate':'100.00'},{'game_id':'另一房间'},{'template_package_id':self.template.pk},{'requires_escort_qualification':True},{'required_players':1,'required_player_types':[{'type_id':self.kind.pk,'count':1}]}]
        for delta in changes:
            response=self.post(PREFIX+'orders/',dict(raw,**delta));self.assertIn(response.status_code,(400,409),response.content)
            self.assertFalse(Order.objects.exists());self.assertFalse(Operation.objects.exists())
        self.assertEqual(self.post(PREFIX+'orders/',dict(raw,received=False)).status_code,400)
        self.assertEqual(self.post(PREFIX+'orders/',dict(raw,request_key=raw['request_key'].upper(),operation_id=raw['operation_id'].upper())).status_code,400)
        response=self.post(PREFIX+'quote/',self.payload(customer_ref='customer:'+str(other.pk)))
        self.assertEqual(response.json()['customer']['bound'],False)
        successful=self.post(PREFIX+'orders/',raw);self.assertEqual(successful.status_code,201,successful.content)
        self.assertEqual(successful.json()['request_payload'],raw)
    def test_custom_routes_require_real_session_csrf_and_actor_header(self):
        client=Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(PREFIX+'options/').status_code,401)
        client.get('/staff/login/');token=client.cookies['csrftoken'].value
        logged=client.post('/staff/login/',{'username':self.actor.username,'password':'synthetic-test-password','csrfmiddlewaretoken':token});self.assertEqual(logged.status_code,302)
        self.assertEqual(self.post(PREFIX+'quote/',self.payload(),client=client).status_code,403)
        res=self.post(PREFIX+'quote/',self.payload(),client=client,HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value);self.assertEqual(res.status_code,200,res.content)
        self.assertEqual(client.post(PREFIX+'quote/',self.payload(),content_type='application/json',HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value).status_code,400)


class CustomBusyAcceptFixture(CustomFixture):
    def targeted_for(self, *players):
        order, raw, quote, dto = self.created(self.payload(
            fulfillment_mode='targeted', required_players=len(players),
            required_player_types=[], target_player_ids=[p.pk for p in players],
        ))
        self.assertTrue(order.paid)
        self.assertEqual(order.status, Order.STATUS_WAITING)
        self.assertFalse(order.order_players.exists())
        self.assertEqual(order.designations.filter(status='pending').count(), len(players))
        return order

    def accept_as(self, order, player):
        from rest_framework.test import APIClient
        client = APIClient()
        client.force_authenticate(player.user)
        return client.post('/api/player/order/' + order.order_no + '/designation/accept', {}, format='json')

    def legacy_order_for(self, player, status=Order.STATUS_WAITING, mode='public', order_type=Order.ORDER_TYPE_NORMAL):
        return Order.objects.create(
            order_no='L01-' + uuid.uuid4().hex[:12], package=self.template,
            boss_wechat='synthetic-l01-boss', required_players=1,
            total_price_per_hour=50, total_amount=100, paid=True,
            fulfillment_mode=mode, target_player=player if mode == 'targeted' else None,
            order_type=order_type, status=status,
        )


class CustomBusyAcceptTests(CustomBusyAcceptFixture, TestCase):
    def test_second_paid_invitation_rechecks_cross_order_busy_after_first_accept(self):
        import json
        from rest_framework.test import APIClient
        player = self.player('l01-two-invitations')
        first = self.targeted_for(player)
        second = self.targeted_for(player)
        client = APIClient()
        client.force_authenticate(player.user)
        invitations = client.get('/api/player/designation-invitations')
        self.assertEqual(invitations.status_code, 200, invitations.content)
        self.assertEqual({r['order_no'] for r in invitations.json()}, {first.order_no, second.order_no})
        accepted = self.accept_as(first, player)
        self.assertEqual(accepted.status_code, 200, accepted.content)
        first.refresh_from_db()
        self.assertEqual(first.status, Order.STATUS_READY_TO_START)
        self.assertEqual(first.order_players.filter(player=player).count(), 1)
        before = list(second.status_logs.values_list('id', flat=True))
        rejected = self.accept_as(second, player)
        second.refresh_from_db()
        print('CUSTOM_BUSY_ACCEPT_HTTP', json.dumps({
            'test': self.id(), 'quote_and_create_succeeded_for_both': True,
            'invitations_http': invitations.status_code,
            'first_accept_http': accepted.status_code, 'first_status': first.status,
            'second_accept_http': rejected.status_code, 'second_body': rejected.json(),
            'second_status': second.status, 'second_members': second.order_players.count(),
            'second_invitation': second.designations.get(player=player).status,
        }, ensure_ascii=False), flush=True)
        self.assertEqual(rejected.status_code, 400, rejected.content)
        self.assertIn('当前已有进行中的订单', rejected.json()['detail'])
        self.assertEqual(second.status, Order.STATUS_WAITING)
        self.assertTrue(second.paid)
        self.assertFalse(second.order_players.exists())
        invitation = second.designations.get(player=player)
        self.assertEqual(invitation.status, OrderDesignation.STATUS_PENDING)
        self.assertIsNone(invitation.responded_at)
        self.assertEqual(list(second.status_logs.values_list('id', flat=True)), before)
        player.refresh_from_db()
        self.assertEqual(player.total_orders, 1)
        self.assertEqual(Order.objects.count(), 2)
        self.assertEqual(DispatchReceipt.objects.count(), 2)
        self.assertEqual(Operation.objects.filter(action='dispatch.create_custom', status='succeeded').count(), 2)
        self.assertFalse(PlayerEarning.objects.exists())
        self.assertFalse(WalletLedger.objects.exists())

    def test_unfilled_order_allows_second_accept_and_original_invitation_replay(self):
        player = self.player('l01-replay')
        partner = self.player('l01-partner')
        first = self.targeted_for(player, partner)
        second = self.targeted_for(player)
        accepted = self.accept_as(first, player)
        self.assertEqual(accepted.status_code, 200, accepted.content)
        first.refresh_from_db()
        self.assertEqual(first.status, Order.STATUS_WAITING)
        invitation = first.designations.get(player=player)
        responded_at = invitation.responded_at
        logs_before = list(first.status_logs.values_list('id', flat=True))
        replay = self.accept_as(first, player)
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertEqual(replay.json(), accepted.json())
        # An accepted but unfilled WAITING order is not busy under the old rule.
        accepted_second = self.accept_as(second, player)
        self.assertEqual(accepted_second.status_code, 200, accepted_second.content)
        second.refresh_from_db()
        self.assertEqual(second.status, Order.STATUS_READY_TO_START)
        # Replaying the original accepted invite must not acquire another slot,
        # even now that this player has another busy order.
        replay = self.accept_as(first, player)
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertEqual(replay.json(), accepted.json())
        invitation.refresh_from_db()
        self.assertEqual(invitation.responded_at, responded_at)
        self.assertEqual(first.order_players.filter(player=player).count(), 1)
        self.assertEqual(list(first.status_logs.values_list('id', flat=True)), logs_before)
        # Preserve the pre-existing full-lineup state guard, not a new busy error.
        full_replay = self.accept_as(second, player)
        self.assertEqual(full_replay.status_code, 400, full_replay.content)
        self.assertEqual(full_replay.json()['detail'], '当前订单状态不能接受指定邀请')
        player.refresh_from_db()
        self.assertEqual(player.total_orders, 2)
        self.assertEqual(OrderPlayer.objects.filter(player=player).count(), 2)

    def test_existing_three_busy_statuses_reject_first_custom_accept(self):
        for index, status in enumerate((Order.STATUS_PENDING_PAYMENT, Order.STATUS_READY_TO_START, Order.STATUS_IN_PROGRESS)):
            with self.subTest(status=status):
                player = self.player('l01-busy-status-' + str(index))
                invited = self.targeted_for(player)
                busy = self.legacy_order_for(player, status=status)
                OrderPlayer.objects.create(order=busy, player=player)
                response = self.accept_as(invited, player)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn('当前已有进行中的订单', response.json()['detail'])
                self.assertFalse(invited.order_players.exists())
                self.assertEqual(invited.designations.get(player=player).status, 'pending')

    def test_other_statuses_renewals_and_inactive_history_do_not_become_busy(self):
        cases = [
            (Order.ORDER_TYPE_NORMAL, Order.STATUS_WAITING, True),
            (Order.ORDER_TYPE_NORMAL, Order.STATUS_COMPLETED, True),
            (Order.ORDER_TYPE_NORMAL, Order.STATUS_CANCELLED, True),
            (Order.ORDER_TYPE_RENEWAL, Order.STATUS_IN_PROGRESS, True),
            (Order.ORDER_TYPE_NORMAL, Order.STATUS_READY_TO_START, False),
        ]
        for index, (order_type, status, active) in enumerate(cases):
            with self.subTest(order_type=order_type, status=status, active=active):
                player = self.player('l01-not-busy-' + str(index))
                invited = self.targeted_for(player)
                other = self.legacy_order_for(player, status=status, order_type=order_type)
                OrderPlayer.objects.create(order=other, player=player, is_active=active)
                response = self.accept_as(invited, player)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(invited.order_players.filter(player=player).count(), 1)
                invited.refresh_from_db()
                self.assertEqual(invited.status, Order.STATUS_READY_TO_START)

    def test_noncustom_public_and_targeted_invitations_keep_existing_accept_behavior(self):
        from datetime import timedelta
        from django.utils import timezone
        for mode in ('public', 'targeted'):
            with self.subTest(mode=mode):
                player = self.player('l01-catalog-' + mode)
                invited = self.legacy_order_for(player, mode=mode)
                self.assertEqual(invited.staff_custom_snapshot, {})
                OrderDesignation.objects.create(order=invited, player=player, expires_at=timezone.now() + timedelta(minutes=10))
                busy = self.legacy_order_for(player, status=Order.STATUS_READY_TO_START)
                OrderPlayer.objects.create(order=busy, player=player)
                response = self.accept_as(invited, player)
                self.assertEqual(response.status_code, 200, response.content)
                invited.refresh_from_db()
                # The inherited paid-order wrapper advances public orders too.
                self.assertEqual(invited.status, Order.STATUS_READY_TO_START)
                self.assertEqual(invited.order_players.filter(player=player).count(), 1)


class CustomBusyAcceptConcurrencyTests(CustomBusyAcceptFixture, TransactionTestCase):
    def test_two_first_accepts_serialize_on_existing_opening_lock_and_recheck_busy(self):
        import json
        import time
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from django.db import connection, transaction, close_old_connections
        from rest_framework.test import APIClient
        player = self.player('l01-concurrent-first-accept')
        first = self.targeted_for(player)
        second = self.targeted_for(player)
        client = APIClient()
        client.force_authenticate(player.user)
        started = Event()
        pids = []

        def second_accept():
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.append(cursor.fetchone()[0])
                started.set()
                response = client.post('/api/player/order/' + second.order_no + '/designation/accept', {}, format='json')
                return response.status_code, response.json()
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                first_response = self.accept_as(first, player)
                self.assertEqual(first_response.status_code, 200, first_response.content)
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    blocker = cursor.fetchone()[0]
                future = pool.submit(second_accept)
                self.assertTrue(started.wait(5))
                deadline = time.monotonic() + 5
                observed = None
                while time.monotonic() < deadline:
                    with connection.cursor() as cursor:
                        cursor.execute('''SELECT locktype, mode, granted, classid, objid, objsubid,
                            pg_blocking_pids(pid) FROM pg_locks
                            WHERE pid=%s AND NOT granted AND locktype='advisory'
                            AND classid=714203 AND objid=1 AND objsubid=2''', [pids[0]])
                        rows = cursor.fetchall()
                    if rows and blocker in rows[0][-1]:
                        observed = rows[0]
                        break
                    time.sleep(.01)  # Poll an actual PG wait, never infer one from time.
                self.assertIsNotNone(observed, 'Expected exact existing opening lock held by the first HTTP acceptance')
                self.assertFalse(future.done())
                print('CUSTOM_BUSY_ACCEPT_LOCK', json.dumps({
                    'test': self.id(), 'waiter_pid': pids[0], 'blocker_pid': blocker,
                    'lock': observed, 'first_http_before_commit': first_response.status_code,
                    'new_lock_introduced': False,
                }), flush=True)
            second_status, second_body = future.result(timeout=10)
        first.refresh_from_db()
        second.refresh_from_db()
        print('CUSTOM_BUSY_ACCEPT_CONCURRENT_HTTP', json.dumps({
            'test': self.id(), 'first_accept_http': first_response.status_code,
            'second_accept_http': second_status, 'second_body': second_body,
            'first_status': first.status, 'second_status': second.status,
            'first_members': first.order_players.count(), 'second_members': second.order_players.count(),
        }, ensure_ascii=False), flush=True)
        self.assertEqual(second_status, 400, second_body)
        self.assertIn('当前已有进行中的订单', second_body['detail'])
        self.assertEqual(first.status, Order.STATUS_READY_TO_START)
        self.assertEqual(second.status, Order.STATUS_WAITING)
        self.assertEqual(first.order_players.filter(player=player).count(), 1)
        self.assertFalse(second.order_players.exists())
        self.assertEqual(second.designations.get(player=player).status, 'pending')
        player.refresh_from_db()
        self.assertEqual(player.total_orders, 1)
