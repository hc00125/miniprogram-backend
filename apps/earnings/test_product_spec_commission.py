"""Frozen purchase commission contract, real PostgreSQL and real ledger."""
from decimal import Decimal
from django.test import TestCase, override_settings
from django.core.exceptions import ValidationError as ModelValidationError
from django.db import connection, transaction, IntegrityError
from django.contrib import admin
from django.test import RequestFactory
from django.contrib.auth.models import User
from apps.catalog.models import Package, PackageSpec, PlayerType
from apps.orders.models import Order, OrderPlayer
from apps.orders.services import create_order, grab_order, start_timer, complete_order
from apps.earnings.models import PlayerEarning, PlayerWallet, WalletLedger

@override_settings(FISH_CRACKER_EXCHANGE_RATE=10)
class ProductSpecCommissionTests(TestCase):
    def setUp(self):
        self.boss=User.objects.create_user('psc-boss')
        self.low=PlayerType.objects.create(pk=10,name='psc-entertainment',priority=2)
        self.high=PlayerType.objects.create(pk=3,name='psc-gold',priority=5)
        self.package=Package.objects.create(name='psc-ordinary',base_price=100,player_count=1)
        self.spec=PackageSpec.objects.create(package=self.package,name='psc-low-tier',price=100,required_player_type=self.low)
    def player(self,name,kind):
        from apps.players.models import Player
        return Player.objects.create(user=User.objects.create_user(name),name=name,player_type=kind,is_online=True,status=Player.STATUS_APPROVED)
    def order(self):
        return create_order({'boss_wechat':'synthetic-psc','package_id':self.package.pk,'spec_id':self.spec.pk},self.boss)
    def test_order_snapshot_database_range_constraint(self):
        order=self.order()
        for rate in (-1,101):
            with self.subTest(rate=rate):
                with self.assertRaises(IntegrityError),transaction.atomic():
                    Order.objects.filter(pk=order.pk).update(commission_rate_snapshot=rate)

    def test_low_level_grab_25_tier_uses_25_not_personal_discount(self):
        player=self.player('psc-low-25',self.low)
        order=self.order();order=grab_order(order.order_no,player,self.boss)
        member=order.order_players.get()
        self.assertEqual((order.commission_rate_snapshot,member.commission_rate_snapshot),(25,25))
        order.paid=True;order.status=Order.STATUS_COMPLETED;order.save()
        self.assertEqual(PlayerEarning.objects.get(order=order).commission_rate,25)

    def test_multiple_actual_levels_share_one_purchased_rate(self):
        self.package.player_count=2;self.package.save()
        self.spec.commission_rate=16;self.spec.save()
        a=self.player('psc-multi-low',self.low);b=self.player('psc-multi-high',self.high)
        order=self.order();grab_order(order.order_no,a,self.boss);order=grab_order(order.order_no,b,self.boss)
        b.player_type=self.low;b.save()
        self.assertEqual(list(order.order_players.order_by('id').values_list('commission_rate_snapshot',flat=True)),[16,16])
        order.paid=True;order.status=Order.STATUS_COMPLETED;order.save()
        self.assertEqual(list(PlayerEarning.objects.filter(order=order).values_list('commission_rate',flat=True)),[16,16])
        self.assertEqual(sum(PlayerEarning.objects.filter(order=order).values_list('net_amount',flat=True)),840)

    def test_zero_spec_and_override_zero_or_custom_take_priority(self):
        from apps.earnings.models import OrderCommissionOverride
        from apps.earnings.settlements import create_order_earnings,recalculate_pending_order_earnings
        from apps.earnings.platform_fees import protect_order_margin
        for rate,override,expected in [(0,None,0),(16,0,0),(16,37.45,Decimal('37.45'))]:
            with self.subTest(rate=rate,override=override):
                self.spec.commission_rate=rate;self.spec.save()
                order=self.order();player=self.player('psc-zero-'+str(expected)+str(rate),self.low)
                OrderPlayer.objects.create(order=order,player=player)
                if override is not None:OrderCommissionOverride.objects.create(order=order,commission_rate=override,reason='合成显式覆盖')
                protect_order_margin(order)
                order.paid=True;order.status=Order.STATUS_COMPLETED;order.save()
                earning=PlayerEarning.objects.get(order=order)
                self.assertEqual(earning.commission_rate,expected)
                ledger_count=WalletLedger.objects.count()
                self.spec.commission_rate=99;self.spec.save()
                create_order_earnings(order);recalculate_pending_order_earnings(order)
                earning.refresh_from_db();self.assertEqual(earning.commission_rate,expected)
                self.assertEqual(WalletLedger.objects.count(),ledger_count)

    def test_new_renewal_uses_root_freeze_after_catalog_and_level_changes(self):
        from apps.orders.renewals import create_renewal_order
        self.spec.commission_rate=16;self.spec.save()
        root=self.order();player=self.player('psc-renew',self.high)
        root=grab_order(root.order_no,player,self.boss)
        root.paid=True;root.status=Order.STATUS_READY_TO_START;root.save()
        self.spec.commission_rate=95;self.spec.save()
        child,_=create_renewal_order(root.order_no,self.boss)
        self.assertEqual((child.commission_policy,child.commission_rate_snapshot,child.order_players.get().commission_rate_snapshot),('product-spec-v1',16,16))
        child.paid=True;child.status=Order.STATUS_COMPLETED;child.save()
        root.status=Order.STATUS_COMPLETED;root.save()
        earning=PlayerEarning.objects.get(order=root)
        self.assertEqual((earning.gross_amount,earning.commission_rate,earning.net_amount),(2000,16,1680))

    def test_no_spec_package_config_and_no_type_do_not_infer_16(self):
        player=self.player('psc-no-type',self.low)
        order=create_order({'package_id':self.package.pk,'boss_wechat':'synthetic'},self.boss)
        self.assertEqual(order.commission_rate_snapshot,25)
        self.assertEqual(OrderPlayer.objects.create(order=order,player=player).commission_rate_snapshot,25)
        self.package.commission_rate=Decimal('31.25');self.package.save()
        next_order=create_order({'package_id':self.package.pk,'boss_wechat':'synthetic'},self.boss)
        self.assertEqual(next_order.commission_rate_snapshot,Decimal('31.25'))
        self.spec.required_player_type=None;self.spec.save()
        self.assertEqual(self.order().commission_rate_snapshot,25)

    def test_frozen_order_and_member_cannot_be_repriced_by_save(self):
        self.spec.commission_rate=16;self.spec.save()
        order=self.order();player=self.player('psc-immutable',self.high)
        member=OrderPlayer.objects.create(order=order,player=player)
        order.commission_rate_snapshot=99;order.commission_policy='';order.save()
        member.commission_rate_snapshot=99;member.save()
        order.refresh_from_db();member.refresh_from_db()
        self.assertEqual((order.commission_policy,order.commission_rate_snapshot,member.commission_rate_snapshot),('product-spec-v1',16,16))

    def test_merged_same_rate_purchase_freezes_one_rate(self):
        self.spec.required_player_type=None;self.spec.commission_rate=16;self.spec.save()
        other=PackageSpec.objects.create(package=self.package,name='other-same-rate',price=50,commission_rate=16)
        order=create_order({'boss_wechat':'synthetic','items':[{'package_id':self.package.pk,'spec_id':self.spec.pk},{'package_id':self.package.pk,'spec_id':other.pk}]},self.boss)
        self.assertEqual((order.commission_rate_snapshot,order.total_amount),(16,150))

    def test_merged_purchase_different_rates_keep_each_purchased_source(self):
        self.spec.required_player_type=None;self.spec.commission_rate=16;self.spec.save()
        other=PackageSpec.objects.create(package=self.package,name='other-rate',price=300,commission_rate=25)
        order=create_order({'boss_wechat':'synthetic','items':[{'package_id':self.package.pk,'spec_id':self.spec.pk},{'package_id':self.package.pk,'spec_id':other.pk}]},self.boss)
        player=self.player('v2-merged',self.high)
        order=grab_order(order.order_no,player,self.boss)
        PackageSpec.objects.all().update(commission_rate=99)
        order.paid=True;order.status=Order.STATUS_COMPLETED;order.save()
        earning=PlayerEarning.objects.get(order=order)
        self.assertEqual((earning.gross_amount,earning.commission_amount,earning.net_amount),(4000,910,3090))
        self.assertEqual([(row['rate'],row['gross'],row['commission']) for row in earning.source_snapshot['purchase_components']],[('16.00','1000.00','160.00'),('25.00','3000.00','750.00')])
        self.assertEqual(WalletLedger.objects.get(reference_type='earning',reference_id=earning.pk).delta,3090)
        from apps.earnings.settlements import recalculate_pending_order_earnings
        from apps.earnings.models import OrderCommissionOverride
        recalculate_pending_order_earnings(order)
        earning.refresh_from_db();self.assertEqual(earning.net_amount,3090)
        OrderCommissionOverride.objects.create(order=order,commission_rate=0,reason='合成覆盖0')
        recalculate_pending_order_earnings(order)
        earning.refresh_from_db();self.assertEqual((earning.commission_rate,earning.net_amount),(0,4000))

    def test_legacy_designated_pricing_freezes_the_effective_purchased_tier(self):
        self.spec.commission_rate=25;self.spec.save()
        gold_spec=PackageSpec.objects.create(package=self.package,name='gold-purchased',price=200,required_player_type=self.high,commission_rate=16)
        gold=self.player('psc-designated-gold',self.high)
        order=create_order({'boss_wechat':'synthetic','package_id':self.package.pk,'spec_id':self.spec.pk,'designated_players':[gold.pk]},self.boss)
        self.assertEqual(order.total_amount,200)
        self.assertEqual(order.commission_rate_snapshot,Decimal('16'),'指定计费真正买到的是gold-purchased，不是基础规格')

    def test_overview_reports_product_policy_without_implying_personal_tier_discount(self):
        from rest_framework.test import APIClient
        player=self.player('psc-overview',self.low)
        client=APIClient();client.force_authenticate(player.user)
        response=client.get('/api/player/earnings/overview')
        self.assertEqual(response.data['commission_policy'],'product-spec-v1')
        self.assertEqual(response.data['commission_rate_source'],'purchased_spec')
        self.assertIsNone(response.data['mini_ordinary_commission_rate'])

    def test_staff_new_policy_segments_query_and_financial_report(self):
        from datetime import timedelta
        from unittest.mock import patch
        from django.utils import timezone
        from apps.staff_console.models import StaffAccount,Operation
        from apps.orders.staff_roster_models import StaffServiceSegment
        import uuid
        self.spec.commission_rate=16;self.spec.save()
        order=self.order();a=self.player('psc-outgoing',self.low);c=self.player('psc-incoming',self.high)
        order=grab_order(order.order_no,a,self.boss)
        from apps.payments.services import create_payment,mark_payment_paid
        mark_payment_paid(create_payment(order.order_no,'wechat'),third_trade_no='psc-staff-synthetic')
        order.refresh_from_db()
        actor=User.objects.create_user('psc-staff')
        StaffAccount.objects.create(user=actor,display_name='合成客服',permissions=['staff_console.access_console','staff_console.replace_roster'])
        self.client.force_login(actor)
        response=self.client.get('/staff/api/operations/orders/'+order.order_no+'/')
        self.assertTrue(response.json()['data']['can_replace'],response.content)
        t0=timezone.now()+timedelta(seconds=1)
        with patch('django.utils.timezone.now',return_value=t0):order=start_timer(order,a,self.boss)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=900)):
            op=str(uuid.uuid4())
            response=self.client.post('/staff/api/operations/orders/'+order.order_no+'/replace/',{'operation_id':op,'outgoing_member_id':order.order_players.get().pk,'incoming_player_id':c.pk,'reason':'合成客服换人'},content_type='application/json',HTTP_X_STAFF_ACTOR=str(actor.pk))
        self.assertEqual(response.status_code,200,response.content)
        self.assertTrue(Operation.objects.filter(pk=op).exists())
        self.spec.commission_rate=25;self.spec.save()
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=3600)):complete_order(order,c,self.boss)
        segments=list(StaffServiceSegment.objects.filter(order=order).order_by('id'))
        self.assertEqual([(s.start_seconds,s.end_seconds,s.commission_rate,s.net_amount) for s in segments],[(0,900,Decimal('16'),Decimal('210')),(900,3600,Decimal('16'),Decimal('630'))])
        from apps.admin_api.daily_billing import build_daily_billing_report
        report=build_daily_billing_report(timezone.localdate())
        self.assertEqual(report['summary']['platform_commission_fish'],Decimal('160'))
        self.assertEqual(report['summary']['player_wages_fish'],Decimal('840'))
        self.assertEqual(sum(PlayerEarning.objects.filter(order=order).values_list('commission_amount',flat=True)),Decimal('160'))

    def test_legacy_renewal_copies_original_member_snapshot_not_current_type(self):
        from apps.orders.renewals import create_renewal_order
        from apps.orders.models import OrderItem
        a=self.player('psc-old-mini',self.low)
        root=Order.objects.create(order_no='psc-v1-root',boss_user=self.boss,boss_wechat='synthetic',package=self.package,required_players=1,total_amount=100,paid=True,status=Order.STATUS_READY_TO_START,commission_policy='standard25-mini16-v1')
        member=OrderPlayer.objects.create(order=root,player=a)
        OrderItem.objects.create(order=root,package=self.package,package_name='synthetic',unit_price=100,amount=100)
        a.player_type=self.high;a.save()
        child,_=create_renewal_order(root.order_no,self.boss)
        self.assertEqual(child.commission_policy,'standard25-mini16-v1')
        self.assertEqual(child.order_players.get().commission_rate_snapshot,member.commission_rate_snapshot)

    def test_admin_decimal_validation_and_database_defaults(self):
        request=RequestFactory().get('/admin/');request.user=User.objects.create_superuser('psc-admin','psc@example.invalid','synthetic')
        from apps.catalog.admin import PackageSpecInline, PackageAdmin
        spec_admin=admin.site._registry[PackageSpec]
        form_class=spec_admin.get_form(request,self.spec)
        self.assertIn('commission_rate',form_class.base_fields,'真实规格后台没有抽成配置')
        package_form=admin.site._registry[Package].get_form(request,self.package)
        self.assertIn('commission_rate',package_form.base_fields)
        self.assertIn('commission_rate',PackageSpecInline.fields)
        for model in (Package,PackageSpec):
            field=model._meta.get_field('commission_rate')
            self.assertEqual(field.default,Decimal('25'))
            for value in ('0','16','25','37.45','100'):
                self.assertEqual(field.clean(value,None),Decimal(value))
            for value in ('-0.01','100.01','NaN','Infinity','16.123','garbage'):
                with self.subTest(model=model.__name__,value=value):
                    with self.assertRaises(ModelValidationError):field.clean(value,None)
            with connection.cursor() as c:
                c.execute('SELECT column_default FROM information_schema.columns WHERE table_name=%s AND column_name=%s',[model._meta.db_table,'commission_rate'])
                self.assertIsNotNone(c.fetchone()[0],'ORM default不是持久DB default')
            with self.assertRaises(IntegrityError),transaction.atomic():
                model.objects.filter(pk=(self.spec if model is PackageSpec else self.package).pk).update(commission_rate=101)
        self.spec.commission_rate=37.45;self.spec.save();self.spec.refresh_from_db()
        self.assertEqual(self.spec.commission_rate,Decimal('37.45'))
        request.user=self.boss
        self.assertFalse(spec_admin.has_change_permission(request,self.spec))

    def test_configured_spec_freezes_before_high_level_grab_and_real_ledger(self):
        self.assertTrue(hasattr(self.spec,'commission_rate'),'购买规格缺少Decimal抽成配置')
        self.spec.commission_rate=Decimal('16');self.spec.save()
        order=self.order()
        self.assertEqual(order.commission_policy,'product-spec-v1')
        self.assertEqual(order.commission_rate_snapshot,Decimal('16'))
        self.spec.commission_rate=Decimal('57');self.spec.save()
        high=self.player('psc-high',self.high)
        order=grab_order(order.order_no,high,self.boss)
        self.assertEqual(order.order_players.get().commission_rate_snapshot,Decimal('16'))
        from apps.payments.services import create_payment, mark_payment_paid
        payment=create_payment(order.order_no,'wechat')
        mark_payment_paid(payment,third_trade_no='psc-synthetic-only')
        order.refresh_from_db()
        order=start_timer(order,high,self.boss)
        complete_order(order,high,self.boss)
        earning=PlayerEarning.objects.get(order=order)
        self.assertEqual((earning.commission_rate,earning.gross_amount,earning.net_amount),(Decimal('16'),Decimal('1000'),Decimal('840')))
        self.assertEqual(PlayerWallet.objects.get(player=high).pending_balance,Decimal('840'))
        self.assertEqual(WalletLedger.objects.get(reference_type='earning',reference_id=earning.pk).delta,Decimal('840'))
