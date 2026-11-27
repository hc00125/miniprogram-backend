"""Synthetic HTTP/PG regression for overtime hourly purchases."""
from datetime import timedelta
from unittest.mock import patch
from django.test import TestCase
from django.utils import timezone
from apps.orders.models import Order
from apps.orders.services import start_timer, complete_order
from apps.dispatch.models import DispatchReceipt
from apps.staff_console.models import Operation
from apps.earnings.models import PlayerEarning, WalletLedger
from .test_renewal_totals import TotalFixture

class OvertimePurchaseTests(TotalFixture, TestCase):
    def test_overtime_new_purchase_keeps_facts_receipts_and_replay(self):
        self.order = self.make_order(1)
        t0 = timezone.now() - timedelta(hours=2)
        with patch('django.utils.timezone.now', return_value=t0):
            self.order = start_timer(self.order, self.player, self.actor)
        root_before = Order.objects.filter(pk=self.order.pk).values().get()
        with patch('django.utils.timezone.now', return_value=t0 + timedelta(hours=1, minutes=30)):
            quote = self.total_preview(1)
            self.assertTrue(quote['can_submit'], quote)
            self.assertEqual(quote['additional_payment_yuan'], '30.00')
            self.assertEqual([a['kind'] for a in quote['allocations']], ['new'])
            payload, result = self.total_adjust(1)
            self.assertEqual(result['received_additional_yuan'], '30.00')
            child = self.order.renewal_orders.get()
            self.assertEqual((child.booked_hours, child.total_amount), (1, 30))
            self.assertEqual(DispatchReceipt.objects.get(order=child).received_amount, 30)
            self.assertEqual(self.post_json(self.total_path(), payload).json(), result)
            self.assertEqual(self.order.renewal_orders.count(), 1)
            self.assertEqual(Operation.objects.filter(action='dispatch.adjust_renewal_total',pk=payload['operation_id']).count(), 1)
            self.assertFalse(PlayerEarning.objects.filter(order=self.order).exists())
            self.assertFalse(WalletLedger.objects.filter(reference_id=self.order.pk).exists())
            self.assertEqual(Order.objects.filter(pk=self.order.pk).values().get(), root_before)

    def test_crossing_original_boundary_after_preview_still_allows_purchase(self):
        self.order = self.make_order(1)
        t0 = timezone.now() - timedelta(hours=2)
        with patch('django.utils.timezone.now', return_value=t0):
            self.order = start_timer(self.order, self.player, self.actor)
        with patch('django.utils.timezone.now', return_value=t0 + timedelta(minutes=59)):
            payload = self.total_payload(1)
        with patch('django.utils.timezone.now', return_value=t0 + timedelta(hours=3)):
            response = self.post_json(self.total_path(), payload)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['received_additional_yuan'], '30.00')
        self.assertEqual(self.order.renewal_orders.count(), 1)

    def test_completed_overtime_purchase_recalculates_pending_wage(self):
        t0 = timezone.now() - timedelta(hours=6)
        with patch('django.utils.timezone.now', return_value=t0):
            self.order = start_timer(self.order, self.player, self.actor)
        with patch('django.utils.timezone.now', return_value=t0 + timedelta(hours=5)):
            complete_order(self.order, self.player, self.actor)
        self.order.refresh_from_db()
        before = PlayerEarning.objects.get(order=self.order)
        self.assertEqual(str(before.net_amount), '1008.00')
        before_id, review = before.pk, before.review_until
        root_before = Order.objects.filter(pk=self.order.pk).values().get()
        payload, result = self.total_adjust(3)
        before.refresh_from_db()
        self.assertEqual((before.pk, before.review_until, before.status), (before_id, review, 'pending'))
        self.assertEqual(str(before.net_amount), '1260.00')
        self.assertEqual(result['received_additional_yuan'], '30.00')
        self.assertEqual(WalletLedger.objects.filter(entry_type='earning_adjusted', reference_id=before.pk).count(), 1)
        self.assertEqual(Order.objects.filter(pk=self.order.pk).values().get(), root_before)
        self.assertEqual(self.post_json(self.total_path(), payload).json(), result)
        self.assertEqual(WalletLedger.objects.filter(entry_type='earning_adjusted', reference_id=before.pk).count(), 1)
