"""Isolated PostgreSQL business tests; no staff auth or transport stubs."""
from datetime import timedelta
from decimal import Decimal
import importlib.util
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.catalog.models import Package, PlayerType
from apps.players.models import Player
from apps.earnings.models import PlayerEarning, PlayerWallet, WalletLedger, OrderCommissionOverride
from .models import Order, OrderPlayer, OrderItem
from .services import start_timer, complete_order, pause_order, resume_order


@override_settings(KOOK_ENABLED=False, FISH_CRACKER_EXCHANGE_RATE=10)
class StaffRosterTests(TestCase):
    def setUp(self):
        self.actor = User.objects.create_user(username='roster-actor')
        self.boss = User.objects.create_user(username='roster-boss')
        self.kind = PlayerType.objects.create(name='roster-pro', priority=10)
        self.mini, _ = PlayerType.objects.get_or_create(pk=2, defaults={'name': '技术陪', 'priority': 1})
        self.a = self.player('A', self.mini)
        self.c = self.player('C')
        self.package = Package.objects.create(name='roster-normal', base_price=100, player_count=1)
        self.order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no='ROSTER00001', package=self.package,
            boss_user=self.boss, boss_wechat='roster-boss', required_players=1,
            total_amount=100, total_price_per_hour=100, paid=True,
            status=Order.STATUS_READY_TO_START)
        OrderItem.objects.create(order=self.order, package=self.package, package_name=self.package.name,
            unit_price=100, amount=100)
        self.member = OrderPlayer.objects.create(order=self.order, player=self.a)
        self.t0 = timezone.now() + timedelta(seconds=1)

    def player(self, name, kind=None):
        user = User.objects.create_user(username='roster-'+name)
        return Player.objects.create(user=user, name='roster-'+name, player_type=kind or self.kind,
            status=Player.STATUS_APPROVED, is_online=True, can_accept_orders=True)

    def replace(self, member=None, incoming=None, at=None):
        self.assertIsNotNone(importlib.util.find_spec('apps.orders.staff_roster'), '受控换人业务尚未实现')
        from .staff_roster import replace_order_member
        with patch('django.utils.timezone.now', return_value=at or self.t0):
            return replace_order_member(order_no=self.order.order_no,
                outgoing_member_id=(member or self.member).pk,
                incoming_player_id=(incoming or self.c).pk, operator=self.actor, reason='客服确认换人')

    def test_before_start_preserves_original_member_and_grab_time_without_penalty(self):
        grab_time = self.member.grab_time
        result = self.replace()
        self.assertEqual(result['order_no'], self.order.order_no)
        self.member.refresh_from_db()
        self.assertFalse(self.member.is_active)
        self.assertEqual(self.member.player_id, self.a.pk)
        self.assertEqual(self.member.grab_time, grab_time)
        self.assertEqual(self.order.order_players.get().player_id, self.c.pk)
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 2)
        from .staff_roster_models import StaffRosterChange
        change = StaffRosterChange.objects.get(order=self.order)
        self.assertEqual(change.operator_id, self.actor.pk)
        self.assertEqual(change.reason, '客服确认换人')
        self.assertEqual(change.effective_seconds, 0)
        from .cancellation_models import PlayerCancellationRecord, PlayerDiscipline
        self.assertFalse(PlayerCancellationRecord.objects.exists())
        self.assertFalse(PlayerDiscipline.objects.exists())
        self.assertFalse(WalletLedger.objects.exists())
        self.assertEqual(self.order.status, Order.STATUS_READY_TO_START)

    def start(self):
        with patch('django.utils.timezone.now', return_value=self.t0):
            self.order = start_timer(self.order, self.a, self.actor)

    def finish(self, player, seconds):
        with patch('django.utils.timezone.now', return_value=self.t0 + timedelta(seconds=seconds)):
            return complete_order(self.order, player, self.actor)

    def test_running_slot_uses_trusted_seconds_and_individual_commission_snapshots(self):
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=900))
        self.finish(self.c, 3600)
        self.assertTrue(PlayerEarning.objects.filter(order=self.order, player=self.a).exists(), '原名额前段服务收入丢失')
        a = PlayerEarning.objects.get(order=self.order, player=self.a)
        c = PlayerEarning.objects.get(order=self.order, player=self.c)
        self.assertEqual((a.gross_amount, a.commission_amount, a.net_amount),
            (Decimal('250'), Decimal('40'), Decimal('210')))
        self.assertEqual((c.gross_amount, c.commission_amount, c.net_amount),
            (Decimal('750'), Decimal('187.50'), Decimal('562.50')))
        from .staff_roster_models import StaffServiceSegment
        segments = list(StaffServiceSegment.objects.filter(order=self.order).order_by('id'))
        self.assertEqual([(s.start_seconds, s.end_seconds, s.commission_rate) for s in segments],
            [(0, 900, Decimal('16')), (900, 3600, Decimal('25'))])
        self.assertEqual(PlayerWallet.objects.get(player=self.a).pending_balance, a.net_amount)
        self.assertEqual(PlayerWallet.objects.get(player=self.c).pending_balance, c.net_amount)

    def test_prestart_change_starts_service_at_actual_timer_not_grab(self):
        self.replace(at=self.t0 - timedelta(seconds=300))
        with patch('django.utils.timezone.now', return_value=self.t0):
            self.order = start_timer(self.order, self.c, self.actor)
        self.finish(self.c, 3600)
        from .staff_roster_models import StaffServiceSegment
        active = StaffServiceSegment.objects.get(member__player=self.c)
        self.assertEqual(active.started_at, self.t0)
        self.assertFalse(PlayerEarning.objects.filter(order=self.order, player=self.a).exists())
        self.assertEqual(PlayerEarning.objects.get(order=self.order, player=self.c).gross_amount, Decimal('1000'))


    def test_incoming_requires_real_approval_online_and_acceptance_eligibility(self):
        for field, value in [('status', Player.STATUS_DISABLED), ('is_online', False), ('can_accept_orders', False)]:
            with self.subTest(field=field):
                old = getattr(self.c, field)
                setattr(self.c, field, value)
                self.c.save(update_fields=[field])
                with self.assertRaises(ValidationError):
                    self.replace()
                self.assertEqual(self.order.order_players.get().player_id, self.a.pk)
                setattr(self.c, field, old)
                self.c.save(update_fields=[field])

    def test_escort_qualification_uses_original_order_requirement(self):
        from apps.players.escort_models import OrderEscortRequirementSnapshot
        from apps.players.models import PlayerEscortQualification
        OrderEscortRequirementSnapshot.objects.update_or_create(order=self.order,
            defaults={'requires_escort_qualification': True})
        with self.assertRaises(ValidationError):
            self.replace()
        PlayerEscortQualification.objects.create(player=self.c, status=PlayerEscortQualification.STATUS_APPROVED)
        self.replace()
        self.assertEqual(self.order.order_players.get().player_id, self.c.pk)

    def test_incoming_busy_on_another_live_order_is_rejected(self):
        other = Order.objects.create(order_no='ROSTER-BUSY', package=self.package, required_players=1,
            status=Order.STATUS_READY_TO_START, paid=True, total_amount=100)
        OrderPlayer.objects.create(order=other, player=self.c)
        with self.assertRaises(ValidationError):
            self.replace()
        self.assertEqual(self.order.order_players.get().player_id, self.a.pk)

    def test_suspended_player_cannot_enter_via_staff(self):
        from .cancellation_models import PlayerDiscipline
        PlayerDiscipline.objects.create(player=self.c, suspended_until=self.t0 + timedelta(days=1))
        with self.assertRaises(ValidationError):
            self.replace()
        self.assertEqual(self.order.order_players.get().player_id, self.a.pk)

    def test_replacement_cannot_downgrade_a_required_type_slot(self):
        self.member.designated_type_id = self.kind.pk
        self.member.is_designated = True
        self.member.save(update_fields=['designated_type_id', 'is_designated'])
        low = self.player('LOW', self.mini)
        with self.assertRaises(ValidationError):
            self.replace(incoming=low)
        self.assertEqual(self.order.order_players.get().player_id, self.a.pk)

    def test_paused_replacement_and_resume_do_not_pay_pause_seconds(self):
        self.start()
        with patch('django.utils.timezone.now', return_value=self.t0 + timedelta(seconds=900)):
            self.order = pause_order(self.order)
        result = self.replace(at=self.t0 + timedelta(seconds=1800))
        self.assertEqual(result['effective_seconds'], 900)
        with patch('django.utils.timezone.now', return_value=self.t0 + timedelta(seconds=2700)):
            self.order = resume_order(self.order)
        self.finish(self.c, 3600)
        from .staff_roster_models import StaffServiceSegment
        durations = [s.end_seconds - s.start_seconds for s in StaffServiceSegment.objects.filter(order=self.order).order_by('id')]
        self.assertEqual(durations, [900, 900])
        self.assertEqual(PlayerEarning.objects.get(order=self.order, player=self.a).gross_amount, Decimal('500'))
        self.assertEqual(PlayerEarning.objects.get(order=self.order, player=self.c).gross_amount, Decimal('500'))

    def test_historical_member_save_cannot_reprice_saved_snapshot(self):
        self.replace()
        self.a.player_type = self.kind
        self.a.save(update_fields=['player_type'])
        self.member.refresh_from_db()
        self.member.commission_rate_snapshot = Decimal('99')
        self.member.save(update_fields=['commission_rate_snapshot'])
        self.member.refresh_from_db()
        self.assertEqual(self.member.commission_rate_snapshot, Decimal('16'))

    def test_multiplayer_original_slot_tail_and_returning_player_segments(self):
        b = self.player('B')
        self.order.required_players = 2
        self.order.total_amount = 100.001
        self.order.save(update_fields=['required_players', 'total_amount'])
        OrderPlayer.objects.create(order=self.order, player=b)
        self.start()
        first = self.replace(at=self.t0 + timedelta(seconds=600))
        c_member = OrderPlayer.objects.get(pk=first['incoming_member_id'])
        self.a.player_type = self.kind
        self.a.save(update_fields=['player_type'])
        self.replace(member=c_member, incoming=self.a, at=self.t0 + timedelta(seconds=1800))
        self.finish(self.a, 3600)
        self.finish(b, 3600)
        earnings = {e.player_id:e for e in PlayerEarning.objects.filter(order=self.order)}
        self.assertEqual(earnings[b.pk].gross_amount, Decimal('500'))
        self.assertEqual(earnings[b.pk].net_amount, Decimal('375'))
        self.assertEqual(earnings[self.a.pk].gross_amount, Decimal('333.33'))
        self.assertEqual(earnings[self.c.pk].gross_amount, Decimal('166.67'))
        self.assertEqual(sum(e.gross_amount for e in earnings.values()), Decimal('1000'))
        from .staff_roster_models import StaffServiceSegment
        rates = list(StaffServiceSegment.objects.filter(order=self.order, member__player=self.a).order_by('id').values_list('commission_rate', flat=True))
        self.assertEqual(rates, [Decimal('16'), Decimal('25')])
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order, player=self.a).count(), 2)
        self.assertEqual(self.order.order_players.count(), 2)

    def test_legacy_fee_policy_rejects_instead_of_inventing_snapshot(self):
        Order.objects.filter(pk=self.order.pk).update(commission_policy='legacy')
        with self.assertRaises(ValidationError) as caught:
            self.replace()
        self.assertIn('历史抽成', str(caught.exception.detail))
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 1)

    def test_existing_legacy_replacement_history_is_not_reconstructed_from_wall_clock(self):
        from .cancellation_models import PlayerCancellationRecord
        PlayerCancellationRecord.objects.create(order=self.order, player=self.a,
            stage='in_service', replacement_mode='public', reason='历史退出')
        with self.assertRaises(ValidationError) as caught:
            self.replace()
        self.assertIn('历史补位', str(caught.exception.detail))

    def test_nonservice_special_product_rejects_explicitly(self):
        self.package.product_type = Package.PRODUCT_TYPE_SPECIAL
        self.package.save(update_fields=['product_type'])
        with self.assertRaises(ValidationError) as caught:
            self.replace()
        self.assertIn('特殊商品', str(caught.exception.detail))

    def test_stale_outgoing_member_is_a_business_conflict_not_a_server_error(self):
        self.replace()
        with self.assertRaises(ValidationError) as caught:
            self.replace(incoming=self.player('D'))
        self.assertIn('当前成员', str(caught.exception.detail))
        self.assertEqual(self.order.order_players.count(), 1)
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 2)

    def test_admin_zero_override_is_captured_per_segment_and_later_changes_do_not_reprice(self):
        override = OrderCommissionOverride.objects.create(order=self.order, commission_rate=0, reason='管理员零抽成')
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=900))
        override.commission_rate = 50
        override.save(update_fields=['commission_rate'])
        self.finish(self.c, 3600)
        self.assertEqual(PlayerEarning.objects.get(order=self.order, player=self.a).net_amount, Decimal('250'))
        self.assertEqual(PlayerEarning.objects.get(order=self.order, player=self.c).net_amount, Decimal('750'))
        from apps.earnings.settlements import recalculate_pending_order_earnings
        with self.assertRaises(ValidationError):
            recalculate_pending_order_earnings(self.order, operator=self.actor)
        self.assertEqual(PlayerWallet.objects.get(player=self.a).pending_balance, Decimal('250'))

    def test_paid_renewal_revenue_uses_root_service_segments_and_current_lineup(self):
        from .renewals import create_renewal_order
        from apps.payments.models import Payment
        from apps.payments.services import mark_payment_paid
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=900))
        renewal, created = create_renewal_order(self.order.order_no, self.boss, units=1)
        self.assertTrue(created)
        self.assertEqual(list(renewal.order_players.values_list('player_id', flat=True)), [self.c.pk])
        payment = Payment.objects.create(payment_no='ROSTER-RENEW-PAY', order=renewal,
            channel='cash', amount=100, status='paying')
        mark_payment_paid(payment, third_trade_no='isolated-roster-renewal', payload={})
        self.finish(self.c, 7200)
        self.assertEqual(PlayerEarning.objects.get(order=self.order, player=self.a).gross_amount, Decimal('250'))
        self.assertEqual(PlayerEarning.objects.get(order=self.order, player=self.c).gross_amount, Decimal('1750'))
        self.assertFalse(PlayerEarning.objects.filter(order=renewal).exists())

    def test_stale_resume_cannot_double_count_pause_on_controlled_order(self):
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=600))
        with patch('django.utils.timezone.now', return_value=self.t0 + timedelta(seconds=900)):
            paused = pause_order(self.order)
        stale = Order.objects.get(pk=self.order.pk)
        with patch('django.utils.timezone.now', return_value=self.t0 + timedelta(seconds=1800)):
            resumed = resume_order(paused)
            with self.assertRaises(ValidationError):
                resume_order(stale)
        self.order.refresh_from_db()
        self.assertEqual(self.order.paused_duration, 900)
        self.assertFalse(self.order.is_paused)

    def test_pause_reads_latest_controlled_timer_state(self):
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=600))
        stale = Order.objects.get(pk=self.order.pk)
        with patch('django.utils.timezone.now', return_value=self.t0 + timedelta(seconds=900)):
            pause_order(self.order)
        with patch('django.utils.timezone.now', return_value=self.t0 + timedelta(seconds=1800)):
            with self.assertRaises(ValidationError):
                pause_order(stale)
        self.order.refresh_from_db()
        self.assertEqual(self.order.last_paused_at, self.t0 + timedelta(seconds=900))

    def test_current_member_self_exit_does_not_delete_segment_or_apply_penalty(self):
        from .player_cancellations import cancel_player_order
        from .cancellation_models import PlayerCancellationRecord, PlayerDiscipline
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=600))
        with self.assertRaises(ValidationError) as caught:
            cancel_player_order(self.order.order_no, self.c, '主动退出', operator=self.actor)
        self.assertIn('客服换人', str(caught.exception.detail))
        self.assertFalse(PlayerCancellationRecord.objects.exists())
        self.assertFalse(PlayerDiscipline.objects.exists())
        self.assertEqual(self.order.order_players.get().player_id, self.c.pk)

    def test_targeted_product_is_explicitly_not_supported_without_identity_terms(self):
        self.order.fulfillment_mode = Order.FULFILLMENT_MODE_TARGETED
        self.order.target_player = self.a
        self.order.save(update_fields=['fulfillment_mode', 'target_player'])
        with self.assertRaises(ValidationError) as caught:
            self.replace()
        self.assertIn('指定', str(caught.exception.detail))

    def test_surcharge_guard_is_rejected_before_any_lineup_write(self):
        self.order = Order.objects.create(order_no='ROSTER-SURCHARGE', package=self.package,
            required_players=1, surcharge_guarded=True, status=Order.STATUS_READY_TO_START)
        with self.assertRaises(ValidationError) as caught:
            self.replace()
        self.assertIn('加价', str(caught.exception.detail))
        self.assertFalse(self.order.staff_roster_changes.exists())

    def test_partial_unstarted_lineup_allows_controlled_swap_and_later_native_grab(self):
        from .services import grab_order
        b = self.player('B')
        self.order.required_players = 2
        self.order.paid = False
        self.order.status = Order.STATUS_WAITING
        self.order.save(update_fields=['required_players', 'paid', 'status'])
        self.replace()
        self.order = grab_order(self.order.order_no, b, self.actor)
        self.assertEqual(self.order.staff_service_segments.count(), 3)
        self.order.paid = True
        self.order.status = Order.STATUS_READY_TO_START
        self.order.save(update_fields=['paid', 'status'])
        with patch('django.utils.timezone.now', return_value=self.t0):
            self.order = start_timer(self.order, self.c, self.actor)
        self.finish(self.c, 3600)
        self.finish(b, 3600)
        self.assertEqual(PlayerEarning.objects.get(order=self.order, player=b).gross_amount, Decimal('500'))
        self.assertEqual(PlayerEarning.objects.get(order=self.order, player=self.c).gross_amount, Decimal('500'))
        self.assertFalse(PlayerEarning.objects.filter(order=self.order, player=self.a).exists())

    def test_already_finished_slot_is_not_reopened_by_a_swap(self):
        b = self.player('B')
        self.order.required_players = 2
        self.order.save(update_fields=['required_players'])
        OrderPlayer.objects.create(order=self.order, player=b)
        self.start()
        self.finish(self.a, 900)
        with self.assertRaises(ValidationError) as caught:
            self.replace(at=self.t0 + timedelta(seconds=1800))
        self.assertIn('已完成', str(caught.exception.detail))
        self.assertFalse(self.order.staff_roster_changes.exists())

    def test_first_swap_rejects_unknown_teammate_completion_time(self):
        b = self.player('B')
        self.order.required_players = 2
        self.order.save(update_fields=['required_players'])
        OrderPlayer.objects.create(order=self.order, player=b)
        self.start()
        self.finish(b, 900)
        with self.assertRaises(ValidationError) as caught:
            self.replace(at=self.t0 + timedelta(seconds=1800))
        self.assertIn('时段', str(caught.exception.detail))

    def test_order_join_projection_excludes_outgoing_history(self):
        self.replace()
        self.assertFalse(Order.objects.filter(pk=self.order.pk, order_players__player=self.a).exists())
        self.assertTrue(Order.objects.filter(pk=self.order.pk, order_players__player=self.c).exists())
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order, player=self.a).count(), 1)

    def test_real_readers_count_prefetch_exists_and_history_forward_join(self):
        from django.db.models import Count, Exists, OuterRef
        from rest_framework.test import APIRequestFactory, force_authenticate
        from apps.players.order_summary_views import my_orders
        from .kook_notifications import public_snapshot
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=600))
        order = Order.objects.annotate(member_count=Count('order_players')).get(pk=self.order.pk)
        self.assertEqual(order.member_count, 1)
        order = Order.objects.prefetch_related('order_players__player').get(pk=self.order.pk)
        self.assertEqual([m.player_id for m in order.order_players.all()], [self.c.pk])
        active_orders = Order.objects.filter(order_players__player=OuterRef('pk'), status=Order.STATUS_IN_PROGRESS)
        states = dict(Player.objects.filter(pk__in=[self.a.pk, self.c.pk]).annotate(busy=Exists(active_orders)).values_list('pk','busy'))
        self.assertEqual(states, {self.a.pk:False, self.c.pk:True})
        self.assertTrue(Order.objects.filter(pk=self.order.pk).exclude(order_players__player=self.a).exists())
        historic = OrderPlayer.all_objects.select_related('order','player').get(pk=self.member.pk)
        self.assertEqual(historic.order.pk, self.order.pk)
        self.assertEqual(historic.player.pk, self.a.pk)
        self.assertEqual(public_snapshot(order)['participant_count'], 1)
        factory = APIRequestFactory()
        for player, expected in [(self.a, 0), (self.c, 1)]:
            request = factory.get('/isolated-player-orders/')
            force_authenticate(request, user=player.user)
            response = my_orders(request)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.data), expected)

    def test_late_native_backfill_member_has_no_trusted_initial_service_span(self):
        Order.objects.filter(pk=self.order.pk).update(status=Order.STATUS_IN_PROGRESS,
            timer_started_at=self.member.grab_time - timedelta(seconds=60))
        with self.assertRaises(ValidationError) as caught:
            self.replace()
        self.assertIn('补位', str(caught.exception.detail))

    def test_concrete_designation_requires_explicit_identity_projection_support(self):
        from .models import OrderDesignation
        OrderDesignation.objects.create(order=self.order, player=self.a, status='accepted',
            expires_at=self.t0 + timedelta(hours=1))
        with self.assertRaises(ValidationError) as caught:
            self.replace()
        self.assertIn('指定', str(caught.exception.detail))

    def test_refund_before_accrual_blocks_completion_instead_of_missing_reversal(self):
        from apps.payments.models import Payment, Refund
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=900))
        payment = Payment.objects.create(payment_no='ROSTER-REFUND-PAY', order=self.order,
            channel='cash', amount=100, status='paid')
        Refund.objects.create(refund_no='ROSTER-REFUND-EARLY', payment=payment, order=self.order,
            amount=10, status=Refund.STATUS_SUCCEEDED)
        with self.assertRaises(ValidationError) as caught:
            self.finish(self.c, 3600)
        self.assertIn('退款', str(caught.exception.detail))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_IN_PROGRESS)
        self.assertFalse(PlayerEarning.objects.filter(order=self.order).exists())
        self.assertFalse(PlayerWallet.objects.filter(player__in=[self.a, self.c]).exists())

    def test_refund_after_completed_split_uses_existing_reversal_policy_once(self):
        from apps.payments.models import Payment, Refund
        from apps.earnings.adjustments import reverse_refund_earnings
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=900))
        self.finish(self.c, 3600)
        payment = Payment.objects.create(payment_no='ROSTER-REFUND-LATE-PAY', order=self.order,
            channel='cash', amount=100, status='paid')
        refund = Refund.objects.create(refund_no='ROSTER-REFUND-LATE', payment=payment,
            order=self.order, amount=100, status=Refund.STATUS_SUCCEEDED)
        reverse_refund_earnings(refund)
        for player in [self.a, self.c]:
            wallet = PlayerWallet.objects.get(player=player)
            self.assertEqual(wallet.pending_balance, Decimal('0'))
            self.assertEqual(wallet.debt_balance, Decimal('0'))
        self.assertEqual(PlayerEarning.objects.filter(order=self.order).count(), 2)
        self.assertEqual(self.order.staff_service_segments.count(), 2)

    def test_audit_write_failure_rolls_back_member_segments_and_all_funds(self):
        from .staff_roster_models import StaffRosterChange
        with patch.object(StaffRosterChange.objects, 'create', side_effect=RuntimeError('isolated audit failure')):
            with self.assertRaises(RuntimeError):
                self.replace()
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 1)
        self.assertFalse(self.order.staff_service_segments.exists())
        self.assertFalse(StaffRosterChange.objects.filter(order=self.order).exists())
        self.assertFalse(WalletLedger.objects.exists())

    def test_settlement_ledger_failure_rolls_back_completion_and_all_accrual(self):
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=900))
        from apps.earnings import staff_settlements
        original = staff_settlements.write_ledger
        calls = []
        def fail_second(*args, **kwargs):
            calls.append(True)
            if len(calls) == 2:
                raise RuntimeError('isolated second ledger failure')
            return original(*args, **kwargs)
        with patch.object(staff_settlements, 'write_ledger', side_effect=fail_second):
            with self.assertRaises(RuntimeError):
                self.finish(self.c, 3600)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_IN_PROGRESS)
        self.assertFalse(PlayerEarning.objects.filter(order=self.order).exists())
        self.assertFalse(PlayerWallet.objects.filter(player__in=[self.a,self.c]).exists())
        self.assertFalse(WalletLedger.objects.exists())
        self.assertEqual(self.order.staff_service_segments.filter(end_seconds__isnull=True).count(), 1)

    def test_repeat_accrual_is_exactly_once_and_wrong_pending_balance_blocks_release(self):
        from apps.earnings.settlements import create_order_earnings, release_due_earnings
        self.start()
        self.replace(at=self.t0 + timedelta(seconds=900))
        self.finish(self.c, 3600)
        ids = list(PlayerEarning.objects.filter(order=self.order).order_by('id').values_list('id', flat=True))
        ledger_count = WalletLedger.objects.count()
        create_order_earnings(self.order)
        create_order_earnings(self.order)
        self.assertEqual(list(PlayerEarning.objects.filter(order=self.order).order_by('id').values_list('id', flat=True)), ids)
        self.assertEqual(WalletLedger.objects.count(), ledger_count)
        PlayerWallet.objects.filter(player=self.a).update(pending_balance=Decimal('1'))
        due = PlayerEarning.objects.get(order=self.order, player=self.a).review_until + timedelta(seconds=1)
        with self.assertRaises(ValidationError):
            release_due_earnings(now=due, player=self.a)
        self.assertEqual(PlayerWallet.objects.get(player=self.a).pending_balance, Decimal('1'))
        self.assertEqual(WalletLedger.objects.count(), ledger_count)

    def test_terminal_and_missing_timer_are_explicitly_rejected(self):
        for state in [Order.STATUS_COMPLETED, Order.STATUS_CANCELLED, Order.STATUS_IN_PROGRESS]:
            with self.subTest(state=state):
                Order.objects.filter(pk=self.order.pk).update(status=state, timer_started_at=None)
                with self.assertRaises(ValidationError):
                    self.replace()
                self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 1)

    def test_money_tail_for_segment_is_cent_exact_with_zero_duration_excluded(self):
        from apps.earnings.staff_settlements import allocate_seconds
        self.assertEqual(allocate_seconds(Decimal('0.01'), [1,1,1,0]),
            [Decimal('0.01'), Decimal('0'), Decimal('0'), Decimal('0')])
        self.assertEqual(sum(allocate_seconds(Decimal('13.37'), [7,11,31])), Decimal('13.37'))

    def test_business_result_exposes_server_segments_and_decimal_snapshot_strings(self):
        result = self.replace()
        self.assertIn('service_segments', result)
        segments = result['service_segments']
        self.assertEqual([s['player_id'] for s in segments], [self.a.pk,self.c.pk])
        self.assertEqual([s['commission_rate'] for s in segments], ['16.00','25.00'])
        self.assertEqual([s['start_seconds'] for s in segments], [0,0])
        self.assertEqual([s['end_seconds'] for s in segments], [0,None])

    def test_roster_relation_migration_does_not_rebuild_unchanged_database_fk(self):
        from importlib import import_module
        from django.db import migrations
        migration = import_module('apps.orders.migrations.0031_alter_orderplayer_order').Migration
        self.assertIsInstance(migration.operations[0], migrations.SeparateDatabaseAndState)
        self.assertEqual(migration.operations[0].database_operations, [])

    def test_missing_original_commission_snapshot_is_not_invented_for_service_segment(self):
        OrderPlayer.all_objects.filter(pk=self.member.pk).update(commission_rate_snapshot=None)
        self.start()
        with self.assertRaises(ValidationError) as caught:
            self.replace(at=self.t0 + timedelta(seconds=900))
        self.assertIn('抽成快照', str(caught.exception.detail))
        self.assertFalse(self.order.staff_service_segments.exists())
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 1)

