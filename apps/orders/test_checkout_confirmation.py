"""Synthetic cash/spend boundaries; real PostgreSQL, API and ledger writes."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import ClientProfile
from apps.catalog.models import Package
from apps.orders.models import Order
from apps.wallet.models import ClientWallet, ClientWalletLedger, RechargeOrder


VIRTUAL = {
    'WECHAT_VIRTUALPAY_ENABLED': True,
    'WECHAT_APP_ID': 'wx_checkout_fixture', 'WECHAT_APP_SECRET': 'synthetic-only',
    'WECHAT_VIRTUALPAY_OFFER_ID': 'fixture-offer', 'WECHAT_VIRTUALPAY_APP_KEY': 'synthetic-app-key',
    'WECHAT_VIRTUALPAY_ENV': 0, 'WECHAT_VIRTUALPAY_COIN_UNITS_PER_YUAN': 10,
    'ENABLE_MOCK_PAYMENT': False, 'SHARED_SPEND_PLATFORM_APPROVED': True,
    'KOOK_ENABLED': False, 'KOOK_ORDER_EVENTS_ENABLED': False,
}


@override_settings(**VIRTUAL)
class CheckoutCancellationTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='checkout-fix-boss')
        self.profile = ClientProfile.objects.create(user=self.user, openid='checkout-fixture-openid')
        self.package = Package.objects.create(name='fixture', player_count=1, base_price=30)
        self.order = Order.objects.create(order_no='CHECKOUTFIX01', boss_user=self.user,
            package=self.package, required_players=1, total_price_per_hour=30, total_amount=30,
            status=Order.STATUS_PENDING_PAYMENT)
        self.recharge = RechargeOrder.objects.create(recharge_no='RCGFIX01', profile=self.profile,
            amount=Decimal('30.00'), channel=RechargeOrder.CHANNEL_WECHAT_VIRTUAL,
            status=RechargeOrder.STATUS_PAYING, checkout_order_no=self.order.order_no,
            expires_at=timezone.now() + timedelta(minutes=10), notify_payload={
                'mode': 'short_series_coin', 'checkout_order_no': self.order.order_no,
                'wechat_coin_units_per_yuan': 10, 'client_platform': 'android'})
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def cancel(self):
        return self.client.post(f'/api/boss/order/{self.order.order_no}/cancel', {'reason': '老板主动取消'}, format='json')

    def cash(self, status=2):
        return {'errcode': 0, 'order': {'status': status,
            'order_id': self.recharge.recharge_no, 'order_fee': 3000,
            'paid_fee': 3000 if status == 2 else 0,
            'paid_time': 1795294081 if status == 2 else 0,
            'wx_order_id': 'synthetic-cash-transaction' if status == 2 else ''}}

    def test_cancel_checks_unexpired_cash_outside_transaction_and_keeps_paid_review(self):
        def upstream(endpoint, payload):
            self.assertFalse(connection.in_atomic_block, 'cash query must not hold a DB transaction')
            self.assertEqual(endpoint, '/xpay/query_order')
            stored = RechargeOrder.objects.get(pk=self.recharge.pk)
            self.assertTrue(stored.notify_payload.get('checkout_cancellation'), 'cancellation intent must commit before querying cash')
            return self.cash()
        with patch('apps.wallet.coin_recharge.xpay_post', side_effect=upstream) as query:
            response = self.cancel()
        self.assertEqual(query.call_count, 1)
        self.assertEqual(response.status_code, 200, response.data)
        self.order.refresh_from_db(); self.recharge.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_CANCELLED)
        self.assertFalse(self.order.paid)
        self.assertEqual(self.recharge.status, RechargeOrder.STATUS_CREDITED)
        self.assertEqual(self.recharge.notify_payload['checkout_cancellation']['status'], 'paid_review')
        self.assertEqual(response.data['checkout_payment']['status'], 'cancelled_paid')
        self.assertFalse(self.order.payments.exists())
        self.assertEqual(ClientWallet.objects.get(profile=self.profile).balance, Decimal('30.00'))
        self.assertEqual(ClientWalletLedger.objects.filter(entry_type='recharge').count(), 1)

    def test_cancellation_intent_blocks_new_prepare_before_cash_query_returns(self):
        from apps.wallet import order_spend
        from rest_framework.exceptions import ValidationError
        from apps.wallet.services import mark_recharge_paid
        def upstream(endpoint, payload):
            # This runs in the exact gap after intent commits but before the
            # cancellation has a cash result. A fresh spend must not start here.
            mark_recharge_paid(self.recharge)
            with self.assertRaises(ValidationError) as caught:
                order_spend.prepare(self.order.order_no, self.user, allow_credited_checkout_recovery=True)
            self.assertEqual(str(caught.exception.detail['code']), 'CHECKOUT_CANCEL_REQUESTED')
            return self.cash()
        with patch('apps.wallet.coin_recharge.xpay_post', side_effect=upstream):
            response = self.cancel()
        self.assertEqual(response.status_code, 200, response.data)
        from apps.wallet.spend_models import OrderWalletSpend
        self.assertFalse(OrderWalletSpend.objects.filter(order=self.order).exists())

    def test_cancellation_intent_blocks_prepared_first_dispatch(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from rest_framework.exceptions import ValidationError
        from apps.wallet import order_spend, spend_service
        from apps.wallet.services import mark_recharge_paid
        mark_recharge_paid(self.recharge)
        attempt = order_spend.prepare(self.order.order_no, self.user, allow_credited_checkout_recovery=True)
        native = Mock(side_effect=lambda a, session: {'errcode': 0, 'order_id': a.external_id})
        adapter = SimpleNamespace(authenticate=lambda a, code: 'fixture-session', spend=native)
        stored = dict(RechargeOrder.objects.get(pk=self.recharge.pk).notify_payload)
        stored['checkout_cancellation'] = {'status': 'checking', 'operator_id': self.user.pk,
            'reason': '老板主动取消', 'requested_at': timezone.now().isoformat()}
        RechargeOrder.objects.filter(pk=self.recharge.pk).update(notify_payload=stored)
        with self.assertRaises(ValidationError) as caught:
            spend_service.execute(attempt.pk, adapter=adapter, code='fixture', apply=order_spend.fulfill)
        self.assertEqual(str(caught.exception.detail['code']), 'CHECKOUT_CANCEL_REQUESTED')
        self.assertEqual(native.call_count, 0)
        self.assertFalse(self.order.payments.exists())

    def test_unknown_cash_keeps_cancel_intent_and_later_query_finishes_cancel_not_payment(self):
        with patch('apps.wallet.coin_recharge.xpay_post', side_effect=TimeoutError('synthetic network loss')):
            response = self.cancel()
        self.assertEqual(response.status_code, 202, response.data)
        self.order.refresh_from_db(); self.recharge.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_PENDING_PAYMENT)
        self.assertTrue(self.recharge.notify_payload['checkout_cancellation'])
        with patch('apps.wallet.coin_recharge.xpay_post', return_value=self.cash()), \
             patch('apps.wallet.spend_adapter.user_xpay_post') as debit:
            result = self.client.post(f'/api/pay/wechat/virtual/query-order/{self.order.order_no}', {}, format='json')
        self.order.refresh_from_db(); self.recharge.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_CANCELLED)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['status'], 'cancelled')
        self.assertTrue(result.data['checkout_cancel_requested'])
        self.assertFalse(result.data['can_finalize'])
        self.assertEqual(self.recharge.notify_payload['checkout_cancellation']['status'], 'paid_review')
        self.assertFalse(self.order.payments.exists())
        self.assertEqual(debit.call_count, 0)

    def test_late_cash_preserves_cancel_intent_and_never_reopens_order_payment(self):
        from apps.wallet.services import mark_recharge_paid
        stale_payload = dict(self.recharge.notify_payload)
        with patch('apps.wallet.coin_recharge.xpay_post', return_value=self.cash(1)):
            response = self.cancel()
        self.assertEqual(response.status_code, 200, response.data)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_CANCELLED)
        # Simulate an already-started cash query/callback returning an older
        # payload after the business cancellation committed.
        stale_payload['query_order'] = self.cash()['order']
        mark_recharge_paid(self.recharge, 'synthetic-cash-transaction', stale_payload)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.notify_payload['checkout_cancellation']['status'], 'paid_review')
        with patch('apps.wallet.spend_adapter.user_xpay_post') as debit:
            result = self.client.post(f'/api/pay/wechat/virtual/finalize/{self.recharge.recharge_no}',
                {'code': 'unused-fixture-code'}, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['status'], 'cancelled')
        self.assertFalse(result.data['can_finalize'])
        self.assertEqual(debit.call_count, 0)
        mark_recharge_paid(self.recharge, 'synthetic-cash-transaction', stale_payload)
        self.assertEqual(ClientWallet.objects.get(profile=self.profile).balance, Decimal('30.00'))
        self.assertEqual(ClientWalletLedger.objects.filter(reference_id=self.recharge.recharge_no).count(), 1)
        self.assertFalse(self.order.payments.exists())

    def test_cashier_creation_rechecks_order_after_session_exchange(self):
        self.recharge.delete()
        def session(code):
            Order.objects.filter(pk=self.order.pk).update(status=Order.STATUS_WAITING)
            return self.profile.openid, 'synthetic-session'
        with patch('apps.wallet.coin_recharge.exchange_code_for_session', side_effect=session):
            response = self.client.post('/api/pay/wechat/virtual/create',
                {'order_no': self.order.order_no, 'code': 'fixture-fresh-code'},
                format='json', HTTP_X_CLIENT_PLATFORM='android')
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(str(response.data['code']), 'ORDER_NOT_ELIGIBLE')
        self.assertFalse(RechargeOrder.objects.filter(checkout_order_no=self.order.order_no).exists())

    def test_owner_list_and_detail_expose_cash_confirmation_before_expiry(self):
        from apps.orders.serializers import BossOrderDetailSerializer, BossOrderListSerializer
        for serializer in (BossOrderListSerializer, BossOrderDetailSerializer):
            data = serializer(self.order).data
            self.assertIn('checkout_payment', data)
            self.assertEqual(data['checkout_payment']['status'], 'confirming')
            self.assertFalse(data['paid'])
            self.assertNotIn('openid', data['checkout_payment'])

    def test_cancelled_prepared_attempt_does_not_hide_later_cash_confirmation(self):
        from apps.wallet import order_spend
        ClientWallet.objects.filter(profile=self.profile).update(balance=Decimal('30.00'))
        order_spend.prepare(self.order.order_no, self.user)
        with patch('apps.wallet.coin_recharge.xpay_post', side_effect=TimeoutError('synthetic')):
            response = self.cancel()
        self.assertEqual(response.status_code, 202, response.data)
        with patch('apps.wallet.coin_recharge.xpay_post', return_value=self.cash()) as query:
            result = self.client.post(f'/api/pay/wechat/virtual/query-order/{self.order.order_no}', {}, format='json')
        self.assertEqual(query.call_count, 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_CANCELLED)
        self.assertEqual(result.data['cash_status'], 'credited')
        self.assertFalse(result.data['can_finalize'])
        self.assertFalse(self.order.payments.exists())

    def test_late_cash_for_an_already_cancelled_order_is_kept_for_review(self):
        from apps.wallet.services import mark_recharge_paid
        from apps.wallet.coin_recharge import coin_recharge_payload
        Order.objects.filter(pk=self.order.pk).update(status=Order.STATUS_CANCELLED,
            canceled_at=timezone.now(), cancel_reason='已有业务取消')
        mark_recharge_paid(self.recharge, 'synthetic-late-cash', {
            **self.recharge.notify_payload, 'query_order': self.cash()['order']})
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.notify_payload['checkout_cancellation']['status'], 'paid_review')
        self.assertEqual(coin_recharge_payload(self.recharge)['status'], 'cancelled')
        self.assertEqual(ClientWallet.objects.get(profile=self.profile).balance, Decimal('30.00'))

    def test_callback_finishes_recorded_cancellation_without_waiting_for_client_return(self):
        from apps.wallet.services import mark_recharge_paid
        with patch('apps.wallet.coin_recharge.xpay_post', side_effect=TimeoutError('synthetic')):
            response = self.cancel()
        self.assertEqual(response.status_code, 202, response.data)
        mark_recharge_paid(self.recharge, 'synthetic-callback', {
            **self.recharge.notify_payload, 'query_order': self.cash()['order']})
        self.order.refresh_from_db(); self.recharge.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_CANCELLED)
        self.assertFalse(self.order.paid)
        self.assertEqual(self.recharge.notify_payload['checkout_cancellation']['status'], 'paid_review')
        self.assertFalse(self.order.payments.exists())

    def test_cancel_actor_is_rechecked_after_taking_the_order_lock(self):
        from apps.orders.checkout_confirmation import request_checkout_cancellation
        from rest_framework.exceptions import PermissionDenied
        stranger = User.objects.create_user(username='other-checkout-boss')
        with patch('apps.wallet.coin_recharge.xpay_post') as query:
            with self.assertRaises(PermissionDenied):
                request_checkout_cancellation(self.order, stranger, '不属于此老板')
        self.recharge.refresh_from_db()
        self.assertNotIn('checkout_cancellation', self.recharge.notify_payload)
        self.assertEqual(query.call_count, 0)

    def test_inflight_capture_finishes_once_and_returns_the_recorded_cancel_request(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from django.db import connections
        from apps.wallet.services import mark_recharge_paid
        mark_recharge_paid(self.recharge)
        started, release = Event(), Event()
        def remote(endpoint, payload, session, **kwargs):
            self.assertEqual(endpoint, '/xpay/currency_pay')
            started.set()
            self.assertTrue(release.wait(8))
            return {'errcode': 0, 'order_id': payload['order_id']}
        def pay():
            connections.close_all()
            try:
                client = APIClient(); client.force_authenticate(User.objects.get(pk=self.user.pk))
                return client.post(f'/api/pay/wechat/virtual/finalize/{self.recharge.recharge_no}',
                    {'code': 'synthetic-fresh-code'}, format='json')
            finally:
                connections.close_all()
        with patch('apps.wallet.coin_sync.exchange_code_for_session', return_value=(self.profile.openid, 'fixture-session')), \
             patch('apps.wallet.spend_adapter.user_xpay_post', side_effect=remote) as debit, \
             ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(pay)
            try:
                self.assertTrue(started.wait(8))
                cancel = self.cancel()
                self.assertEqual(cancel.status_code, 202, cancel.data)
            finally:
                release.set()
            result = future.result(timeout=10)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertTrue(result.data.get('checkout_cancel_requested'), result.data)
        self.assertEqual(result.data['payment_status'], 'paid')
        self.assertEqual(result.data['status'], 'cancel_pending')
        self.assertEqual(debit.call_count, 1)
        self.order.refresh_from_db()
        self.assertTrue(self.order.paid)
        self.assertEqual(self.order.payments.filter(status='paid').count(), 1)
        self.assertEqual(ClientWallet.objects.get(profile=self.profile).balance, Decimal('0.00'))

    def test_cancelled_order_with_unknown_cash_is_not_classified_unpaid(self):
        from apps.orders.checkout_confirmation import checkout_payment_payload
        Order.objects.filter(pk=self.order.pk).update(status=Order.STATUS_CANCELLED)
        self.order.refresh_from_db()
        stored = dict(self.recharge.notify_payload)
        stored['checkout_cancellation'] = {'status': 'checking', 'operator_id': self.user.pk, 'reason': '取消'}
        RechargeOrder.objects.filter(pk=self.recharge.pk).update(notify_payload=stored)
        state = checkout_payment_payload(self.order)
        self.assertEqual(state['status'], 'cancelled_checking')
        self.assertIn('核实', state['detail'])

    def test_failed_current_cash_query_does_not_reuse_an_old_unpaid_snapshot(self):
        stored = dict(self.recharge.notify_payload)
        stored['query_order'] = self.cash(1)['order']
        RechargeOrder.objects.filter(pk=self.recharge.pk).update(notify_payload=stored)
        with patch('apps.wallet.coin_recharge.xpay_post', side_effect=TimeoutError('synthetic')):
            response = self.cancel()
        self.assertEqual(response.status_code, 202, response.data)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_PENDING_PAYMENT)
