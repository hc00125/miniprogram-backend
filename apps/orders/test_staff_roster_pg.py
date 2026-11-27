"""True PostgreSQL double-connection races; transport disabled by kit.

Mocks are only scheduling barriers / trusted clock, not ORM or settlement.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch
from datetime import timedelta

from django.db import connections
from django.test import TransactionTestCase, override_settings
from rest_framework.exceptions import ValidationError
from apps.earnings.models import PlayerEarning
from .models import Order, OrderPlayer
from . import test_staff_roster as fixtures
from .services import start_timer, complete_order
from .staff_roster import replace_order_member


@override_settings(KOOK_ENABLED=False, FISH_CRACKER_EXCHANGE_RATE=10)
class StaffRosterPGTests(TransactionTestCase):
    setUp = fixtures.StaffRosterTests.setUp
    player = fixtures.StaffRosterTests.player

    def worker(self, callback):
        connections.close_all()
        try:
            callback()
            return 'ok'
        except ValidationError:
            return 'rejected'
        finally:
            connections.close_all()

    def replace(self, incoming=None):
        return replace_order_member(order_no=self.order.order_no, outgoing_member_id=self.member.pk,
            incoming_player_id=(incoming or self.c).pk, operator=self.actor, reason='PG并发换人')

    def test_completion_revalidates_current_member_after_waiting_for_order_lock(self):
        with patch('django.utils.timezone.now', return_value=self.t0):
            self.order = start_timer(self.order, self.a, self.actor)
        checked = Event()
        proceed = Event()
        from . import services
        original = services.ensure_order_player
        def barrier(order, player):
            original(order, player)
            if player.pk == self.a.pk:
                checked.set()
                if not proceed.wait(5):
                    raise AssertionError('completion barrier timed out')
        with patch('apps.orders.services.ensure_order_player', side_effect=barrier), patch('django.utils.timezone.now', return_value=self.t0 + timedelta(seconds=900)):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.worker, lambda: complete_order(self.order, self.a, self.actor))
                try:
                    self.assertTrue(checked.wait(5))
                    self.replace()
                finally:
                    proceed.set()
                self.assertEqual(future.result(timeout=10), 'rejected')
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_IN_PROGRESS)
        self.assertFalse(PlayerEarning.objects.filter(order=self.order).exists())
        self.assertEqual(self.order.order_players.get().player_id, self.c.pk)

    def test_two_swaps_of_same_member_serialize_and_only_one_changes_history(self):
        from concurrent.futures import TimeoutError as FutureTimeout
        from .staff_roster_models import StaffRosterChange
        d = self.player('D')
        holding, release, second_entered = Event(), Event(), Event()
        original = StaffRosterChange.objects.create
        def hold_audit(*args, **kwargs):
            obj = original(*args, **kwargs)
            holding.set()
            if not release.wait(5):
                raise AssertionError('audit barrier timed out')
            return obj
        def second():
            second_entered.set()
            return self.replace(d)
        with patch.object(StaffRosterChange.objects, 'create', side_effect=hold_audit):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.worker, self.replace)
                try:
                    self.assertTrue(holding.wait(5))
                    other = pool.submit(self.worker, second)
                    self.assertTrue(second_entered.wait(5))
                    with self.assertRaises(FutureTimeout):
                        other.result(timeout=0.2)
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=10), 'ok')
                self.assertEqual(other.result(timeout=10), 'rejected')
        self.assertEqual(StaffRosterChange.objects.filter(order=self.order).count(), 1)
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 2)
        self.assertEqual(self.order.order_players.count(), 1)

    def test_completion_winning_lock_prevents_later_swap_and_accrues_once(self):
        from concurrent.futures import TimeoutError as FutureTimeout
        from .staff_roster_models import StaffRosterChange
        from apps.earnings import settlements
        holding, release, second_entered = Event(), Event(), Event()
        with patch('django.utils.timezone.now', return_value=self.t0):
            self.order = start_timer(self.order, self.a, self.actor)
        original = settlements.create_order_earnings
        def hold_earnings(*args, **kwargs):
            holding.set()
            if not release.wait(5):
                raise AssertionError('earning barrier timed out')
            return original(*args, **kwargs)
        def second():
            second_entered.set()
            return self.replace()
        # Signal's imported callable is patched, but it delegates real accounting.
        with patch('apps.earnings.signals.create_order_earnings', side_effect=hold_earnings), patch('django.utils.timezone.now', return_value=self.t0 + timedelta(seconds=3600)):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.worker, lambda: complete_order(self.order, self.a, self.actor))
                try:
                    self.assertTrue(holding.wait(5))
                    other = pool.submit(self.worker, second)
                    self.assertTrue(second_entered.wait(5))
                    with self.assertRaises(FutureTimeout):
                        other.result(timeout=0.2)
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=10), 'ok')
                self.assertEqual(other.result(timeout=10), 'rejected')
        self.assertEqual(PlayerEarning.objects.filter(order=self.order).count(), 1)
        self.assertFalse(StaffRosterChange.objects.filter(order=self.order).exists())
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_COMPLETED)

    def test_same_incoming_across_two_orders_is_reserved_once(self):
        from concurrent.futures import TimeoutError as FutureTimeout
        from .staff_roster_models import StaffRosterChange
        b = self.player('B')
        other_order = Order.objects.create(order_no='ROSTER-PG-OTHER', package=self.package,
            required_players=1, status=Order.STATUS_READY_TO_START, paid=True, total_amount=100)
        other_member = OrderPlayer.objects.create(order=other_order, player=b)
        holding, release, entered = Event(), Event(), Event()
        original = StaffRosterChange.objects.create
        def hold_audit(*args, **kwargs):
            obj = original(*args, **kwargs)
            holding.set()
            if not release.wait(5):
                raise AssertionError('incoming barrier timed out')
            return obj
        def second():
            entered.set()
            replace_order_member(order_no=other_order.order_no, outgoing_member_id=other_member.pk,
                incoming_player_id=self.c.pk, operator=self.actor, reason='并发接替两个订单')
        with patch.object(StaffRosterChange.objects, 'create', side_effect=hold_audit):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.worker, self.replace)
                try:
                    self.assertTrue(holding.wait(5))
                    other = pool.submit(self.worker, second)
                    self.assertTrue(entered.wait(5))
                    with self.assertRaises(FutureTimeout):
                        other.result(timeout=0.2)
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=10), 'ok')
                self.assertEqual(other.result(timeout=10), 'rejected')
        self.assertEqual(OrderPlayer.objects.filter(player=self.c).count(), 1)
        self.assertEqual(other_order.order_players.get().player_id, b.pk)
