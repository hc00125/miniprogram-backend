from decimal import Decimal
from django.test import TestCase
from apps.catalog.models import Package, PlayerType
from apps.orders.models import Order, OrderPlayer
from apps.players.models import Player
from apps.earnings.models import OrderCommissionOverride, PlayerEarning


class ConfirmedCommissionTests(TestCase):
    def test_new_member_discount_survives_type_rename(self):
        package = Package.objects.create(name='普通陪玩改名回归', player_count=1, base_price=100)
        for type_id, old_name, new_name in ((2, '技术mini', '技术陪'), (10, '娱乐mini', '娱乐陪')):
            with self.subTest(type_id=type_id):
                player_type = PlayerType.objects.create(pk=type_id, name=old_name, priority=1)
                player_type.name = new_name
                player_type.save(update_fields=['name'])
                player = Player.objects.create(name=new_name, player_type=player_type)
                order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no=f'renamed-{type_id}', boss_wechat='offline', package=package, required_players=1)
                membership = OrderPlayer.objects.create(order=order, player=player)
                membership.refresh_from_db()
                self.assertEqual(membership.commission_rate_snapshot, Decimal('16.00'))

    def test_future_display_names_do_not_change_discount(self):
        package = Package.objects.create(name='任意改名', player_count=1, base_price=100)
        for type_id in (2, 10):
            with self.subTest(type_id=type_id):
                player_type = PlayerType.objects.create(pk=type_id, name=f'以后改成其他名称{type_id}', priority=99)
                player = Player.objects.create(name=f'陪玩{type_id}', player_type=player_type)
                order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no=f'future-name-{type_id}', boss_wechat='offline', package=package, required_players=1)
                self.assertEqual(OrderPlayer.objects.create(order=order, player=player).commission_rate_snapshot, Decimal('16.00'))

    def test_old_mini_name_on_other_id_does_not_grant_discount(self):
        package = Package.objects.create(name='同名不同等级', player_count=1, base_price=100)
        for type_id, name in ((20, '娱乐mini'), (21, '技术mini')):
            with self.subTest(type_id=type_id):
                player = Player.objects.create(name=name, player_type=PlayerType.objects.create(pk=type_id, name=name, priority=1))
                order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no=f'other-id-{type_id}', boss_wechat='offline', package=package, required_players=1)
                self.assertEqual(OrderPlayer.objects.create(order=order, player=player).commission_rate_snapshot, Decimal('25.00'))

    def test_other_current_type_ids_keep_standard_rate(self):
        package = Package.objects.create(name='其他等级', player_count=1, base_price=100)
        for type_id, name in ((1, '女陪'), (3, '金牌陪'), (4, '魔王陪'), (11, '技术女陪'), (12, '情绪陪'), (13, '银牌陪')):
            with self.subTest(type_id=type_id):
                player = Player.objects.create(name=name, player_type=PlayerType.objects.create(pk=type_id, name=name, priority=1))
                order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no=f'other-type-{type_id}', boss_wechat='offline', package=package, required_players=1)
                self.assertEqual(OrderPlayer.objects.create(order=order, player=player).commission_rate_snapshot, Decimal('25.00'))

    def test_discount_type_ids_do_not_discount_escort_or_nonordinary(self):
        from apps.players.models import PlayerEscortQualification
        for type_id in (2, 10):
            player = Player.objects.create(name=f'优惠等级{type_id}', player_type=PlayerType.objects.create(pk=type_id, name=f'优惠等级{type_id}', priority=1))
            PlayerEscortQualification.objects.create(player=player, status=PlayerEscortQualification.STATUS_APPROVED)
            for product_type, escort in (('normal', True), ('guarantee', False)):
                with self.subTest(type_id=type_id, product_type=product_type, escort=escort):
                    package = Package.objects.create(name=f'限制商品{type_id}{product_type}', player_count=1, base_price=100, product_type=product_type, requires_escort_qualification=escort)
                    order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no=f'bound-{type_id}-{product_type}', boss_wechat='offline', package=package, required_players=1)
                    self.assertEqual(OrderPlayer.objects.create(order=order, player=player).commission_rate_snapshot, Decimal('25.00'))

    def test_existing_standard_snapshot_is_not_repriced_after_type_change(self):
        package = Package.objects.create(name='保留已有快照', player_count=1, base_price=100)
        player = Player.objects.create(name='原标准等级', player_type=PlayerType.objects.create(pk=3, name='金牌陪', priority=1))
        order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no='keep-existing-25', boss_wechat='offline', package=package, required_players=1, total_amount=100, paid=True)
        membership = OrderPlayer.objects.create(order=order, player=player)
        self.assertEqual(membership.commission_rate_snapshot, Decimal('25.00'))
        player.player_type = PlayerType.objects.create(pk=10, name='娱乐陪', priority=1)
        player.save(update_fields=['player_type'])
        membership.save()
        membership.refresh_from_db()
        self.assertEqual(membership.commission_rate_snapshot, Decimal('25.00'))
        order.status = Order.STATUS_COMPLETED
        order.save()
        self.assertEqual(PlayerEarning.objects.get(order=order).commission_rate, Decimal('25.00'))

    def test_paid_renewal_keeps_root_member_snapshot_after_upgrade(self):
        package = Package.objects.create(name='续单沿用快照', player_count=1, base_price=100)
        player = Player.objects.create(name='续单陪玩', player_type=PlayerType.objects.create(pk=2, name='技术陪', priority=1))
        order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no='renewal-root-16', boss_wechat='offline', package=package, required_players=1, total_amount=100, paid=True)
        membership = OrderPlayer.objects.create(order=order, player=player)
        self.assertEqual(membership.commission_rate_snapshot, Decimal('16.00'))
        player.player_type = PlayerType.objects.create(pk=3, name='金牌陪', priority=1)
        player.save(update_fields=['player_type'])
        membership.save()
        renewal = Order.objects.create(commission_policy='standard25-mini16-v1', order_no='renewal-child-16', boss_wechat='offline', package=package, required_players=1, total_amount=40, paid=True, status=Order.STATUS_COMPLETED, order_type=Order.ORDER_TYPE_RENEWAL, parent_order=order)
        order.status = Order.STATUS_COMPLETED
        order.save()
        earning = PlayerEarning.objects.get(order=order)
        self.assertEqual(earning.commission_rate, Decimal('16.00'))
        self.assertEqual(earning.gross_amount, Decimal('1400.00'))
        self.assertEqual(earning.net_amount, Decimal('1400.00') * Decimal('0.84'))
        self.assertFalse(PlayerEarning.objects.filter(order=renewal).exists())

    def test_new_mixed_roster_uses_16_only_for_mini_and_freezes_level(self):
        package = Package.objects.create(name='普通陪玩', player_count=2, base_price=100)
        order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no='new-policy', boss_wechat='offline', package=package, required_players=2, total_amount=100, paid=True)
        for type_id, name in ((10, '娱乐陪'), (3, '金牌陪')):
            player = Player.objects.create(name=name, player_type=PlayerType.objects.create(pk=type_id, name=name, priority=1))
            OrderPlayer.objects.create(order=order, player=player)
            if type_id == 10:
                player.player_type = PlayerType.objects.create(pk=4, name='魔王陪', priority=6); player.save()
        order.status = Order.STATUS_COMPLETED; order.save()
        rates = list(PlayerEarning.objects.filter(order=order).order_by('player_id').values_list('commission_rate',flat=True))
        self.assertEqual(rates, [Decimal('16'), Decimal('25')])

    def test_mini_discount_excludes_nonordinary_and_other_businesses(self):
        from apps.earnings.commission_policy import ordinary_rate
        from apps.earnings.personal_commission import get_surcharge_commission
        from apps.patronage.models import PatronageSettings, PlayerPatronageConfig
        from apps.patronage.pricing import catalog_data
        player=Player.objects.create(name='mini',player_type=PlayerType.objects.create(pk=2,name='技术陪',priority=3))
        package=Package.objects.create(name='nonordinary',player_count=1,base_price=100,product_type='guarantee')
        order=Order.objects.create(commission_policy='standard25-mini16-v1', order_no='nonordinary',boss_wechat='offline',package=package,required_players=1)
        self.assertEqual(ordinary_rate(order,player),25)
        self.assertEqual(get_surcharge_commission(player)['commission_rate'],'25.00')
        PlayerPatronageConfig.objects.create(player=player,hourly_rate_yuan=40)
        self.assertEqual(catalog_data(player)['commission_rate'],'0.25')
        self.assertEqual(catalog_data(player)['packages'][-1]['kind'],'day_pass')

    def test_legacy_order_keeps_original_default_and_earnings_remain_idempotent(self):
        from apps.earnings.settlements import create_order_earnings
        package=Package.objects.create(name='historical',player_count=1,base_price=100)
        player=Player.objects.create(name='old-pro',player_type=PlayerType.objects.create(name='技术pro',priority=4))
        order=Order.objects.create(order_no='old-policy',boss_wechat='offline',package=package,required_players=1,total_amount=100,paid=True,commission_policy='')
        OrderPlayer.objects.create(order=order,player=player)
        order.status=Order.STATUS_COMPLETED;order.save()
        before=PlayerEarning.objects.get(order=order)
        self.assertEqual(before.commission_rate,16)
        from apps.earnings.models import EarningsConfig
        EarningsConfig.objects.all().update(default_commission_rate=25)
        create_order_earnings(order);before.refresh_from_db()
        self.assertEqual(before.commission_rate,16)

    def test_overview_advertises_new_default_without_mutating_legacy_config(self):
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient
        from apps.earnings.wallet import get_earnings_config
        user=get_user_model().objects.create_user('overview-new')
        Player.objects.create(user=user,name='overview-new',player_type=PlayerType.objects.create(pk=2,name='技术陪',priority=3))
        config=get_earnings_config();before=config.default_commission_rate
        c=APIClient();c.force_authenticate(user)
        r=c.get('/api/player/earnings/overview')
        self.assertEqual(r.status_code,200)
        self.assertEqual(Decimal(str(r.data['default_commission_rate'])),25)
        self.assertEqual(r.data['commission_policy'],'product-spec-v1')
        config.refresh_from_db();self.assertEqual(config.default_commission_rate,before)

    def test_explicit_zero_override_is_not_silently_replaced(self):
        package = Package.objects.create(name='专属', player_count=1, base_price=100)
        player = Player.objects.create(name='mini', player_type=PlayerType.objects.create(pk=10,name='娱乐陪', priority=2))
        order = Order.objects.create(commission_policy='standard25-mini16-v1', order_no='explicit-zero', boss_wechat='offline', package=package, required_players=1, total_amount=100, paid=True)
        OrderPlayer.objects.create(order=order, player=player)
        OrderCommissionOverride.objects.create(order=order, commission_rate=0, reason='个人商品明确例外')
        order.status=Order.STATUS_COMPLETED; order.save()
        self.assertEqual(PlayerEarning.objects.get(order=order).commission_rate, 0)
