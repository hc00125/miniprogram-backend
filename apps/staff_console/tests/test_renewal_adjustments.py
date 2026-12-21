"""Contract v1. Real session/CSRF, ORM, PostgreSQL and native settlement.

Synthetic fixtures only. This suite is self-contained (no private fixture imports).
"""
import json
import uuid
from decimal import Decimal
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, transaction, DatabaseError
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.catalog.models import Package, PlayerType
from apps.dispatch.models import Customer, DispatchReceipt
from apps.dispatch.services import quote, create_dispatch
from apps.orders.models import Order, OrderPlayer, OrderItem, OrderStatusLog
from apps.orders.services import grab_order, start_timer, complete_order, pause_order, resume_order
from apps.players.models import Player
from apps.staff_console.models import Operation, StaffAccount
from apps.earnings.models import PlayerEarning, PlayerWallet, WalletLedger


class AdjustmentFixture:
    def setUp(self):
        self.actor = get_user_model().objects.create_user(username='hours-staff', password='synthetic-only', is_superuser=True)
        self.client = Client(enforce_csrf_checks=True)
        self.client.get('/staff/login/')
        response = self.client.post('/staff/login/', {'username':self.actor.username, 'password':'synthetic-only',
            'csrfmiddlewaretoken':self.client.cookies['csrftoken'].value})
        self.assertEqual(response.status_code, 302, response.content)
        self.package = Package.objects.create(name='synthetic hourly', base_price=Decimal('30'), player_count=1, commission_rate=Decimal('16'))
        self.customer = Customer.objects.create(nickname='synthetic offline customer', created_by=self.actor)
        self.kind = PlayerType.objects.create(name='synthetic type', priority=0)
        self.player = Player.objects.create(name='synthetic player', player_type=self.kind, status='approved', is_online=True)
        self.order = self.make_order(2)
        self.creation, self.child = self.renew()

    def make_order(self, hours):
        data = dict(customer_ref='customer:'+str(self.customer.pk), package_id=self.package.pk, hours=hours)
        q = quote(data, self.actor)
        data.update(quote_version=q['quote_version'], received=True, receipt_note='synthetic receipt', request_key=uuid.uuid4())
        order, _ = create_dispatch(data, self.actor)
        return grab_order(order.order_no, self.player)

    def post_json(self, path, data, client=None, actor=None):
        client = client or self.client
        return client.post(path, json.dumps(data), content_type='application/json',
            HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value, HTTP_X_STAFF_ACTOR=str((actor or self.actor).pk))

    def renew(self, units=1):
        base = '/staff/api/dispatch/orders/'+self.order.order_no+'/'
        q = self.post_json(base+'renewal-quote/', {'units':units})
        self.assertEqual(q.status_code,200,q.content)
        data = dict(operation_id=str(uuid.uuid4()), units=units, quote_version=q.json()['quote_version'], received=True,
            received_amount_yuan=q.json()['total_amount_yuan'], receipt_note='synthetic original received')
        r = self.post_json(base+'renewals/',data)
        self.assertEqual(r.status_code,201,r.content)
        return r.json(), Order.objects.get(order_no=r.json()['renewal_order_no'])

    def adjustment_path(self, suffix='duration-adjustments/', child=None):
        return '/staff/api/dispatch/renewals/'+(child or self.child).order_no+'/'+suffix

    def preview(self, hours, child=None):
        r = self.post_json(self.adjustment_path('duration-preview/',child), {'target_hours':str(hours)})
        self.assertEqual(r.status_code,200,r.content)
        return r.json()

    def adjustment_payload(self, hours, child=None):
        q = self.preview(hours,child)
        self.assertTrue(q['can_submit'],q)
        return dict(operation_id=str(uuid.uuid4()), target_hours=str(hours), quote_version=q['quote_version'],
            reason='synthetic unperformed suffix', service_unperformed_confirmed=True, refund_unpaid_confirmed=True)

    def adjust(self, hours, child=None):
        data = self.adjustment_payload(hours,child)
        r = self.post_json(self.adjustment_path(child=child),data)
        self.assertEqual(r.status_code,201,r.content)
        return data,r.json()


class RenewalAdjustmentTests(AdjustmentFixture, TestCase):
    def test_all_history_and_original_creation_readback_after_zero(self):
        second_receipt,second=self.renew()
        self.adjust(0)
        detail=self.client.get('/staff/api/dispatch/orders/'+self.order.order_no+'/')
        self.assertEqual(detail.status_code,200,detail.content)
        records=detail.json().get('renewal_adjustment_records')
        self.assertIsNotNone(records,detail.json())
        self.assertEqual([r['order_no'] for r in records],[self.child.order_no,second.order_no])
        row=records[0]
        self.assertEqual((row['original_hours'],row['original_amount_yuan'],row['original_received_amount_yuan']),('2','60.00','60.00'))
        self.assertEqual((row['original_receipt_id'],row['original_status'],row['original_paid']),(self.creation['receipt_id'],Order.STATUS_COMPLETED,True))
        self.assertEqual((row['effective_hours'],row['effective_amount_yuan'],row['pending_refund_yuan']),('0','0.00','60.00'))
        self.assertEqual(len(row['adjustments']),1)
        self.assertTrue(row['can_adjust'])
        self.assertEqual(detail.json()['effective_service_amount_yuan'],'120.00')
        self.assertEqual(detail.json()['recorded_received_amount_yuan'],'180.00')
        r=self.client.get('/staff/api/dispatch/orders/'+self.order.order_no+'/renewals/'+self.creation['operation_id']+'/')
        self.assertEqual(r.status_code,200,r.content);self.assertEqual(r.json(),self.creation)
        Order.objects.filter(pk=second.pk).update(status=Order.STATUS_CANCELLED)
        detail=self.client.get('/staff/api/dispatch/orders/'+self.order.order_no+'/').json()
        row=detail['renewal_adjustment_records'][1]
        self.assertFalse(row['can_adjust']);self.assertTrue(row['block_reason'])
        self.assertEqual(row['original_hours'],'2')

    def test_native_stale_pause_resume_use_locked_state_for_ordinary_orders(self):
        from rest_framework.exceptions import ValidationError
        self.order=start_timer(self.order,self.player,self.actor)
        stale=Order.objects.get(pk=self.order.pk)
        pause_order(self.order)
        paused=Order.objects.get(pk=self.order.pk)
        with self.assertRaises(ValidationError): pause_order(stale)
        resume_order(paused)
        with self.assertRaises(ValidationError): resume_order(paused)
        complete_order(self.order,self.player,self.actor)
        with self.assertRaises(ValidationError): pause_order(stale)

    def test_database_immutable_sources_events_and_unlogged_admin_projection(self):
        from apps.staff_console.models import RenewalPurchase,RenewalAdjustment
        self.adjust(1)
        purchase=RenewalPurchase.objects.get(order=self.child)
        event=RenewalAdjustment.objects.get(purchase=purchase)
        for writer in (
            lambda: RenewalPurchase.objects.filter(pk=purchase.pk).update(original_hours=7),
            lambda: RenewalPurchase.objects.filter(pk=purchase.pk)._raw_delete('default'),
            lambda: RenewalAdjustment.objects.filter(pk=event.pk).update(after_hours=0),
            lambda: RenewalAdjustment.objects.filter(pk=event.pk)._raw_delete('default'),
            lambda: DispatchReceipt.objects.filter(order=self.child).update(received_amount=1),
            lambda: Order.objects.filter(pk=self.child.pk).update(total_amount=1),
            lambda: Order.objects.filter(pk=self.child.pk).update(booked_hours=2),
            lambda: Order.objects.filter(pk=self.child.pk).update(status=Order.STATUS_CANCELLED),
            lambda: OrderItem.objects.filter(order=self.child).update(quantity=2),
        ):
            with self.subTest(writer=writer),self.assertRaises(DatabaseError),transaction.atomic(): writer()
        from django.contrib import admin
        from django.test import RequestFactory
        request=RequestFactory().post('/admin/orders/order/');request.user=self.actor
        self.child.refresh_from_db();self.child.total_amount=1
        with self.assertRaises(DatabaseError),transaction.atomic():
            admin.site._registry[Order].save_model(request,self.child,None,True)
        self.child.refresh_from_db();self.assertEqual(self.child.total_amount,30)

    def test_real_http_zero_restore_original_receipt_and_effective_projection(self):
        root_before = Order.objects.filter(pk=self.order.pk).values().get()
        receipt_before = DispatchReceipt.objects.filter(order=self.child).values().get()
        original_operation = Operation.objects.get(pk=self.creation['operation_id']).result
        for version,hours in enumerate(('1','0','1','2'),1):
            data,result = self.adjust(hours)
            self.assertEqual(result['adjustment_version'],version)
            self.assertEqual(result['after_hours'],hours)
            self.assertEqual(result['actor_id'],self.actor.pk)
            self.assertEqual(result['pending_refund_yuan'],format(Decimal('60')-Decimal(hours)*30,'.2f'))
            self.child.refresh_from_db()
            self.assertEqual(Decimal(str(self.child.booked_hours)),Decimal(hours))
            self.assertEqual(Decimal(str(self.child.total_amount)),Decimal(hours)*30)
            self.assertEqual(self.child.items.get().quantity,int(hours))
            self.assertEqual(self.child.status,Order.STATUS_CANCELLED if hours=='0' else Order.STATUS_COMPLETED)
            replay = self.post_json(self.adjustment_path(),data)
            self.assertEqual(replay.status_code,200,replay.content)
            self.assertEqual(replay.json(),result)
            recovered = self.client.get(self.adjustment_path()+data['operation_id']+'/')
            self.assertEqual(recovered.status_code,200,recovered.content)
            self.assertEqual(recovered.json(),result)
        self.assertEqual(Order.objects.filter(pk=self.order.pk).values().get(),root_before)
        self.assertEqual(DispatchReceipt.objects.filter(order=self.child).values().get(),receipt_before)
        self.assertEqual(Operation.objects.get(pk=self.creation['operation_id']).result,original_operation)
        self.assertFalse(PlayerEarning.objects.exists())
        self.assertFalse(WalletLedger.objects.exists())

    def test_completed_pending_exact_multiplayer_and_original_review_deadlines(self):
        # A separate genuine purchase, three members, cent tails in gross/net.
        self.package.base_price=30.01; self.package.player_count=3; self.package.save()
        self.player=Player.objects.create(name='rounding-1',player_type=self.kind,status='approved',is_online=True)
        self.order=self.make_order(2)
        players=[self.player]+[Player.objects.create(name='rounding-'+str(i),player_type=self.kind,status='approved',is_online=True) for i in (2,3)]
        for p in players[1:]: self.order=grab_order(self.order.order_no,p)
        self.creation,self.child=self.renew()
        t0=timezone.now()-timedelta(hours=2)
        with patch('django.utils.timezone.now',return_value=t0):
            self.order=start_timer(self.order,self.player,self.actor)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(hours=1)):
            for p in players: complete_order(self.order,p,self.actor)
        before=list(PlayerEarning.objects.filter(order=self.order).order_by('id').values())
        root_before=Order.objects.filter(pk=self.order.pk).values().get()
        wallets={w.player_id:(w.available_balance,w.withdrawing_balance,w.withdrawn_total,w.debt_balance) for w in PlayerWallet.objects.all()}
        self.assertEqual([str(e['net_amount']) for e in before],['336.12','336.11','336.11'])
        q=self.preview(1)
        self.assertTrue(q['can_submit'],q)
        self.assertEqual([row['after_net_fish'] for row in q['wage_changes']],['252.08']*3)
        self.assertTrue(all(row['applied_to_pending'] for row in q['wage_changes']))
        data,result=self.adjust(1)
        self.assertEqual(result['wage_changes'],q['wage_changes'])
        after=list(PlayerEarning.objects.filter(order=self.order).order_by('id').values())
        for old,new,row in zip(before,after,q['wage_changes']):
            self.assertEqual((new['id'],new['review_until'],new['status']),(old['id'],old['review_until'],'pending'))
            self.assertEqual(new['net_amount'],Decimal(row['after_net_fish']))
            wallet=PlayerWallet.objects.get(player_id=new['player_id'])
            self.assertEqual(wallet.pending_balance,new['net_amount'])
            self.assertEqual((wallet.available_balance,wallet.withdrawing_balance,wallet.withdrawn_total,wallet.debt_balance),wallets[wallet.player_id])
            ledger=WalletLedger.objects.get(entry_type='earning_adjusted',reference_id=new['id'])
            self.assertEqual((ledger.delta,ledger.balance_after),(Decimal(row['delta_net_fish']),wallet.pending_balance))
        self.assertEqual(Order.objects.filter(pk=self.order.pk).values().get(),root_before)
        self.assertEqual(result['pending_refund_yuan'],'30.01')
        self.assertEqual(self.post_json(self.adjustment_path(),data).json(),result)
        # Completed orders use end_time, not now; zero and restoration remain safe.
        for target in (0,1,2): self.adjust(target)
        self.assertEqual([e.net_amount for e in PlayerEarning.objects.filter(order=self.order).order_by('id')],[e['net_amount'] for e in before])
