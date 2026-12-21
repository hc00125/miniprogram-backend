from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase, override_settings
from django.utils import timezone
from apps.earnings import test_product_spec_commission as fixture
from apps.catalog.models import PackageSpec
from apps.orders.models import Order, OrderPlayer
from apps.orders.services import create_order, grab_order, start_timer, complete_order
from apps.orders.staff_roster import replace_order_member
from apps.orders.staff_roster_models import StaffServiceSegment
from apps.earnings.models import PlayerEarning, WalletLedger, OrderCommissionOverride
from apps.payments.services import create_payment, mark_payment_paid

@override_settings(FISH_CRACKER_EXCHANGE_RATE=10)
class ProductCompatibilityTests(TestCase):
    setUp=fixture.ProductSpecCommissionTests.setUp
    player=fixture.ProductSpecCommissionTests.player
    def test_merged_sources_survive_staff_segments(self):
        self.spec.required_player_type=None;self.spec.commission_rate=16;self.spec.save()
        other=PackageSpec.objects.create(package=self.package,name='v2-three',price=300,commission_rate=25)
        order=create_order({'boss_wechat':'synthetic','items':[{'package_id':self.package.pk,'spec_id':self.spec.pk},{'package_id':self.package.pk,'spec_id':other.pk}]},self.boss)
        a=self.player('v2-merge-out',self.high);b=self.player('v2-merge-in',self.high)
        order=grab_order(order.order_no,a,self.boss)
        mark_payment_paid(create_payment(order.order_no,'wechat'),third_trade_no='v2-merge-segment-local')
        order.refresh_from_db();t0=timezone.now()+timedelta(seconds=1)
        with patch('django.utils.timezone.now',return_value=t0):order=start_timer(order,a,self.boss)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=900)):
            replace_order_member(order_no=order.order_no,outgoing_member_id=order.order_players.get().pk,incoming_player_id=b.pk,operator=self.boss,reason='合成换人')
        PackageSpec.objects.all().update(commission_rate=96)
        # Existing first segment must retain purchased fees; future segment gets
        # explicit zero only if that override was present when it was opened.
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=3600)):complete_order(order,b,self.boss)
        segments=list(StaffServiceSegment.objects.filter(order=order).order_by('id'))
        self.assertEqual([(s.gross_amount,s.commission_amount,s.net_amount) for s in segments],[(1000,Decimal('227.50'),Decimal('772.50')),(3000,Decimal('682.50'),Decimal('2317.50'))])
        self.assertEqual(sum(PlayerEarning.objects.filter(order=order).values_list('commission_amount',flat=True)),910)
        for earning in PlayerEarning.objects.filter(order=order):
            self.assertEqual(WalletLedger.objects.get(reference_type='earning',reference_id=earning.pk).delta,earning.net_amount)
    def test_legacy_named_billing_and_public_slots_freeze_without_current_tiers(self):
        from apps.orders.designations import accept_designation
        self.package.player_count=2;self.package.save()
        self.spec.commission_rate=16;self.spec.save()
        PackageSpec.objects.create(package=self.package,name='v2-gold-source',price=200,commission_rate=25,required_player_type=self.high)
        named=self.player('v2-legacy-named',self.high);public=self.player('v2-legacy-public',self.high)
        order=create_order({'boss_wechat':'synthetic','package_id':self.package.pk,'spec_id':self.spec.pk,'designated_players':[named.pk]},self.boss)
        PackageSpec.objects.all().update(commission_rate=98)
        grab_order(order.order_no,public,self.boss)
        accept_designation(order.order_no,named,named.user)
        order.refresh_from_db()
        self.assertEqual(list(order.order_players.order_by('id').values_list('commission_rate_snapshot',flat=True)),[16,25])
        order.paid=True;order.status=Order.STATUS_COMPLETED;order.save()
        self.assertEqual(list(PlayerEarning.objects.filter(order=order).order_by('id').values_list('commission_rate',flat=True)),[16,25])
    @override_settings(FISH_CRACKER_EXCHANGE_RATE=1)
    def test_same_rate_merged_cent_rounding_keeps_existing_single_tariff(self):
        self.spec.required_player_type=None;self.spec.price=Decimal('.02');self.spec.commission_rate=16;self.spec.save()
        other=PackageSpec.objects.create(package=self.package,name='v2-cent',price=Decimal('.02'),commission_rate=16)
        order=create_order({'boss_wechat':'synthetic','items':[{'package_id':self.package.pk,'spec_id':self.spec.pk},{'package_id':self.package.pk,'spec_id':other.pk}]},self.boss)
        player=self.player('v2-cent-player',self.high)
        order=grab_order(order.order_no,player,self.boss)
        order.paid=True;order.status=Order.STATUS_COMPLETED;order.save()
        earning=PlayerEarning.objects.get(order=order)
        self.assertEqual((earning.gross_amount,earning.commission_amount,earning.net_amount),(Decimal('.04'),Decimal('.01'),Decimal('.03')))

    def test_recalculate_uses_member_purchase_snapshot_not_order_fallback(self):
        from apps.orders.designations import accept_designation
        from apps.earnings.settlements import recalculate_pending_order_earnings
        self.package.player_count=2;self.package.save()
        self.spec.commission_rate=16;self.spec.save()
        PackageSpec.objects.create(package=self.package,name='v2-recalc-gold',price=200,commission_rate=25,required_player_type=self.high)
        named=self.player('v2-recalc-named',self.high);public=self.player('v2-recalc-public',self.high)
        order=create_order({'boss_wechat':'synthetic','package_id':self.package.pk,'spec_id':self.spec.pk,'designated_players':[named.pk]},self.boss)
        accept_designation(order.order_no,named,named.user);order=grab_order(order.order_no,public,self.boss)
        order.paid=True;order.status=Order.STATUS_COMPLETED;order.save()
        before=list(PlayerEarning.objects.filter(order=order).order_by('id').values_list('commission_rate','net_amount'))
        PackageSpec.objects.all().update(commission_rate=99)
        recalculate_pending_order_earnings(order)
        self.assertEqual(list(PlayerEarning.objects.filter(order=order).order_by('id').values_list('commission_rate','net_amount')),before)
        OrderCommissionOverride.objects.create(order=order,commission_rate=0,reason='合成覆盖')
        recalculate_pending_order_earnings(order)
        self.assertEqual(list(PlayerEarning.objects.filter(order=order).values_list('commission_rate',flat=True)),[0,0])

    def test_high_actual_named_lower_billing_consumes_the_lower_purchase(self):
        from apps.orders.designations import accept_designation
        self.spec.commission_rate=16;self.spec.save()
        PackageSpec.objects.create(package=self.package,name='v2-high-spec',price=200,commission_rate=25,required_player_type=self.high)
        named=self.player('v2-low-billing',self.high)
        named.minimum_designated_player_type=self.low;named.save()
        order=create_order({'boss_wechat':'synthetic','package_id':self.package.pk,'spec_id':self.spec.pk,'designated_players':[named.pk]},self.boss)
        accept_designation(order.order_no,named,named.user)
        self.assertEqual(order.order_players.get().commission_rate_snapshot,16)
