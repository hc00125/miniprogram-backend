from decimal import Decimal
from django.test import TestCase
from rest_framework.exceptions import ValidationError
from apps.catalog.models import PackageSpec
from apps.orders.models import Order
from apps.orders import test_composition_pricing as fixture
from apps.orders.designated_drafts import submit_draft

class ProductCompositionTests(TestCase):
    setUp=fixture.StaticCompositionPricingTests.setUp
    make_player=fixture.StaticCompositionPricingTests.make_player
    make_sku=fixture.StaticCompositionPricingTests.make_sku
    create_gold_draft=fixture.StaticCompositionPricingTests.create_gold_draft
    def test_freezes_actual_source_specs_not_base_or_virtual_sku(self):
        # Purchased gold one-person + public two-person source tiers both 16;
        # base three-person and internal virtual SKU deliberately remain 25.
        PackageSpec.objects.filter(package=self.packages[1],required_player_type=self.gold).update(commission_rate=16)
        PackageSpec.objects.filter(package=self.packages[2],required_player_type=self.entertainment).update(commission_rate=16)
        order,_=submit_draft(user=self.boss,draft_id=self.create_gold_draft().pk)
        self.assertEqual(order.commission_rate_snapshot,Decimal('16'),'不能取基础整单或虚拟支付规格25代替真实成交源档位16')
        self.assertEqual(order.commission_policy,'product-spec-v1')
        PackageSpec.objects.all().update(commission_rate=71)
        order.save(update_fields=['boss_note'])
        order.refresh_from_db()
        self.assertEqual(order.commission_rate_snapshot,16)
    def test_mixed_source_rates_preserve_slots_not_actual_player_levels(self):
        from apps.orders.designations import accept_designation
        from apps.orders.services import grab_order
        from apps.earnings.models import PlayerEarning,WalletLedger
        PackageSpec.objects.filter(package=self.packages[2],required_player_type=self.entertainment).update(commission_rate=16)
        order,_=submit_draft(user=self.boss,draft_id=self.create_gold_draft().pk)
        PackageSpec.objects.all().update(commission_rate=93)
        # Accepting a named gold billing source must not consume a public source;
        # two gold actual fulfillers still consume entertainment public slots.
        accept_designation(order.order_no,self.gold_player,self.gold_player.user)
        grab_order(order.order_no,self.public_gold,self.public_gold.user)
        third=self.make_player('v2-third','v2third',self.gold)
        order=grab_order(order.order_no,third,third.user)
        self.assertEqual(list(order.order_players.order_by('id').values_list('commission_rate_snapshot',flat=True)),[25,16,16])
        order.paid=True;order.status=Order.STATUS_COMPLETED;order.save()
        earnings=list(PlayerEarning.objects.filter(order=order).order_by('id'))
        self.assertEqual([e.commission_rate for e in earnings],[25,16,16])
        self.assertEqual(len({e.gross_amount for e in earnings}),2) # original cent-exact equal gross split
        self.assertEqual(sum(e.gross_amount for e in earnings),1000)
        for earning in earnings:
            self.assertEqual(WalletLedger.objects.get(reference_type='earning',reference_id=earning.pk).delta,earning.net_amount)
