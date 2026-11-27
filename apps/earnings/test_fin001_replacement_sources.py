"""FIN-001: a replacement inherits the purchased slot, not the actor tier."""
from decimal import Decimal
from django.contrib.auth.models import User
from django.test import TestCase
from apps.catalog.models import Package, PackageSpec, PlayerType
from apps.players.models import Player
from apps.orders.models import Order, OrderPlayer
from apps.orders.services import create_order, grab_order
from apps.orders.designations import accept_designation
from apps.orders.player_cancellations import cancel_player_order
from apps.orders.replacements import reassign_replacement, accept_replacement_designation
from apps.earnings.models import PlayerEarning, PlayerWallet, WalletLedger


class ReplacementPurchaseSourceTests(TestCase):
    def setUp(self):
        self.boss = User.objects.create_user('fin001-boss')
        self.low = PlayerType.objects.create(name='fin001 entertainment', priority=2)
        self.high = PlayerType.objects.create(name='fin001 gold', priority=5)
        self.package = Package.objects.create(name='fin001 duo', base_price=100, player_count=2)
        self.low_spec = PackageSpec.objects.create(package=self.package, name='entertainment', price=100, required_player_type=self.low, commission_rate=16)
        self.high_spec = PackageSpec.objects.create(package=self.package, name='gold', price=200, required_player_type=self.high, commission_rate=25)
        self.a = self.player('fin001-a')
        self.b = self.player('fin001-b')
        self.c = self.player('fin001-c')
        self.order = create_order({'boss_wechat': 'synthetic-fin001', 'package_id': self.package.pk, 'spec_id': self.low_spec.pk, 'designated_players': [self.a.pk]}, self.boss)
        accept_designation(self.order.order_no, self.a, self.a.user)

    def player(self, name):
        return Player.objects.create(user=User.objects.create_user(name), name=name, player_type=self.high, status=Player.STATUS_APPROVED, is_online=True)

    def cancel(self, player):
        return cancel_player_order(self.order.order_no, player, '合成验收取消', player.user)

    def accept(self, player):
        self.order.refresh_from_db()
        reassign_replacement(self.order, player.pk, self.boss)
        return accept_replacement_designation(self.order.order_no, player, player.user)

    def assert_finances(self, named, public, public_released=False):
        self.order.refresh_from_db()
        self.order.paid = True
        self.order.status = Order.STATUS_COMPLETED
        self.order.save()
        gross = Decimal('500.00') if public_released else Decimal('750.00')
        expected = [(named, 0, '25.00', '125.00', '375.00'), (public, 1, '16.00', '80.00', '420.00')] if public_released else [(named, 0, '25.00', '187.50', '562.50'), (public, 1, '16.00', '120.00', '630.00')]
        for player, index, rate, fee, net in expected:
            member = OrderPlayer.objects.get(order=self.order, player=player)
            earning = PlayerEarning.objects.get(order=self.order, player=player)
            wallet = PlayerWallet.objects.get(player=player)
            ledger = WalletLedger.objects.get(reference_type='earning', reference_id=earning.pk)
            with self.subTest(player=player.name, layer='member'):
                self.assertEqual((member.commission_source_index, member.commission_rate_snapshot), (index, Decimal(rate)))
            with self.subTest(player=player.name, layer='earning'):
                self.assertEqual((earning.gross_amount, earning.commission_rate, earning.commission_amount, earning.net_amount), (gross, Decimal(rate), Decimal(fee), Decimal(net)))
            with self.subTest(player=player.name, layer='wallet'):
                self.assertEqual(wallet.pending_balance, Decimal(net))
            with self.subTest(player=player.name, layer='ledger'):
                self.assertEqual(ledger.delta, Decimal(net))
        self.assertEqual(PlayerEarning.objects.filter(order=self.order).count(), 2)

    def test_named_replacement_before_public_retains_original_purchase(self):
        original = OrderPlayer.objects.get(order=self.order, player=self.a)
        self.assertEqual((original.commission_source_index, original.commission_rate_snapshot), (0, Decimal('25.00')))
        self.cancel(self.a)
        self.accept(self.b)
        grab_order(self.order.order_no, self.c, self.c.user)
        self.assert_finances(self.b, self.c)

    def test_public_before_replacement_does_not_consume_reserved_purchase(self):
        self.cancel(self.a)
        grab_order(self.order.order_no, self.c, self.c.user)
        self.accept(self.b)
        self.assert_finances(self.b, self.c)

    def test_original_named_player_can_return_with_its_purchase(self):
        self.cancel(self.a)
        from apps.orders.cancellation_models import PlayerDiscipline
        PlayerDiscipline.objects.filter(player=self.a).update(suspended_until=None)
        self.a.is_online = True
        self.a.save(update_fields=['is_online'])
        self.accept(self.a)
        grab_order(self.order.order_no, self.c, self.c.user)
        self.assert_finances(self.a, self.c)

    def test_replacement_cancelled_again_keeps_source_and_frozen_rate(self):
        self.cancel(self.a)
        self.accept(self.b)
        self.cancel(self.b)
        d = self.player('fin001-d')
        self.accept(d)
        grab_order(self.order.order_no, self.c, self.c.user)
        from apps.orders.cancellation_models import PlayerCancellationRecord
        self.assertEqual(list(PlayerCancellationRecord.objects.filter(order=self.order).order_by('id').values_list('commission_source_index', 'commission_rate_snapshot')), [(0, Decimal('25')), (0, Decimal('25'))])
        self.assert_finances(d, self.c)

    def test_reassign_pending_replacement_keeps_original_purchase(self):
        self.cancel(self.a)
        self.order.refresh_from_db()
        reassign_replacement(self.order, self.b.pk, self.boss)
        d = self.player('fin001-d')
        self.accept(d)
        grab_order(self.order.order_no, self.c, self.c.user)
        self.assert_finances(d, self.c)

    def test_publish_public_keeps_unfilled_public_source_first(self):
        from apps.orders.replacements import publish_replacement_public
        self.cancel(self.a)
        self.order.refresh_from_db()
        reassign_replacement(self.order, self.b.pk, self.boss)
        publish_replacement_public(self.order, self.boss)
        grab_order(self.order.order_no, self.c, self.c.user)
        grab_order(self.order.order_no, self.b, self.b.user)
        # Existing release-to-public quotation removes the designation price.
        self.assert_finances(self.b, self.c, public_released=True)

    def test_publish_then_reassign_keeps_cancelled_purchase(self):
        from apps.orders.replacements import publish_replacement_public
        self.cancel(self.a)
        self.order.refresh_from_db()
        publish_replacement_public(self.order, self.boss)
        self.accept(self.b)
        grab_order(self.order.order_no, self.c, self.c.user)
        self.assert_finances(self.b, self.c)

    def test_catalog_and_actor_changes_do_not_reprice_replacement(self):
        self.cancel(self.a)
        PackageSpec.objects.filter(package=self.package).update(commission_rate=71)
        PlayerType.objects.filter(pk=self.high.pk).update(priority=99)
        self.b.refresh_from_db()
        self.c.refresh_from_db()
        self.accept(self.b)
        grab_order(self.order.order_no, self.c, self.c.user)
        # Even a later actual tier change cannot change either bought slot.
        Player.objects.filter(pk__in=[self.b.pk, self.c.pk]).update(player_type=self.low)
        self.assert_finances(self.b, self.c)

    def test_missing_historical_metadata_is_not_invented(self):
        from apps.orders.cancellation_models import PlayerCancellationRecord
        self.cancel(self.a)
        PlayerCancellationRecord.objects.filter(order=self.order).update(commission_source_index=None, commission_rate_snapshot=None)
        self.accept(self.b)
        member = OrderPlayer.objects.get(order=self.order, player=self.b)
        self.assertEqual((member.commission_source_index, member.commission_rate_snapshot), (1, Decimal('16')))

    def test_paid_public_replacement_can_fill_cancelled_source(self):
        grab_order(self.order.order_no, self.c, self.c.user)
        self.order.refresh_from_db()
        self.order.paid = True
        self.order.status = Order.STATUS_READY_TO_START
        self.order.save()
        self.cancel(self.a)
        from apps.orders.replacements import publish_replacement_public
        self.order.refresh_from_db()
        publish_replacement_public(self.order, self.boss)
        self.order.status = Order.STATUS_READY_TO_START
        self.order.save(update_fields=['status'])
        grab_order(self.order.order_no, self.b, self.b.user)
        self.assert_finances(self.b, self.c)
