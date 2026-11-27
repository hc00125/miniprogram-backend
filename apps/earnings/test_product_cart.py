"""User's two purchase examples through real routes and real PG ledgers."""
from decimal import Decimal
from django.test import TestCase, override_settings
from django.contrib.auth.models import User
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken
from apps.catalog.models import Package, PackageSpec, PlayerType
from apps.players.models import Player
from apps.orders.models import CartItem, Order
from apps.orders.services import grab_order, start_timer, complete_order
from apps.payments.services import create_payment, mark_payment_paid
from apps.earnings.models import PlayerEarning, WalletLedger, PlayerWallet

@override_settings(FISH_CRACKER_EXCHANGE_RATE=10)
class ProductCartTests(TestCase):
    def setUp(self):
        self.boss=User.objects.create_user('v2-cart-boss')
        self.low=PlayerType.objects.create(name='v2娱乐',priority=10)
        self.gold=PlayerType.objects.create(name='v2金牌',priority=20)
        self.client=APIClient()
        self.client.credentials(HTTP_AUTHORIZATION='Bearer '+str(RefreshToken.for_user(self.boss).access_token))
    def product(self,name,count,kind,rate):
        package=Package.objects.create(name=name,base_price=100,player_count=count)
        return PackageSpec.objects.create(package=package,name=name,price=100,required_player_type=kind,commission_rate=rate)
    def player(self,name,kind):
        return Player.objects.create(user=User.objects.create_user(name),name=name,player_type=kind,status=Player.STATUS_APPROVED,is_online=True)
    def buy(self,specs):
        ids=[]
        for spec in specs:
            ids.append(CartItem.objects.create(user=self.boss,package=spec.package,spec=spec,spec_id_snapshot=str(spec.pk),spec_name=spec.name,price=100,quantity=1).pk)
        response=self.client.post('/api/boss/orders/batch',{'boss_wechat':'v2-synthetic','cart_item_ids':ids},format='json')
        self.assertEqual(response.status_code,201,response.content)
        return list(Order.objects.filter(order_no__in=response.data['order_nos']).order_by('id'))
    def finish(self,order,players):
        for player in players:order=grab_order(order.order_no,player,self.boss)
        mark_payment_paid(create_payment(order.order_no,'wechat'),third_trade_no='v2-local-'+order.order_no)
        order.refresh_from_db();order=start_timer(order,players[0],self.boss)
        for player in players:complete_order(order,player,self.boss)
        earnings=list(PlayerEarning.objects.filter(order=order).order_by('player_id'))
        for earning in earnings:
            self.assertEqual(WalletLedger.objects.get(reference_type='earning',reference_id=earning.pk).delta,earning.net_amount)
            self.assertEqual(PlayerWallet.objects.get(player=earning.player).pending_balance,earning.net_amount)
        return earnings
    def test_two_single_products_one_cart_keep_independent_rates_and_ledgers(self):
        entertainment=self.product('v2单人娱乐',1,self.low,16)
        gold=self.product('v2单人金牌',1,self.gold,25)
        orders=self.buy([entertainment,gold])
        self.assertEqual(len(orders),2)
        self.assertEqual([o.commission_rate_snapshot for o in orders],[16,25])
        self.assertTrue(all(o.items.count()==1 for o in orders))
        PackageSpec.objects.all().update(commission_rate=91)
        # A gold fulfiller on the entertainment purchase still receives 16%.
        a=self.player('v2-cart-high-low',self.gold);b=self.player('v2-cart-high-high',self.gold)
        first=self.finish(orders[0],[a])[0];second=self.finish(orders[1],[b])[0]
        self.assertEqual((first.commission_rate,first.net_amount,second.commission_rate,second.net_amount),(16,840,25,750))
        self.assertEqual(CartItem.objects.filter(user=self.boss).count(),0)
    def test_one_two_person_entertainment_product_different_actual_levels_both_16(self):
        spec=self.product('v2双人娱乐',2,self.low,16)
        order=self.buy([spec])[0]
        a=self.player('v2-dual-low',self.low);b=self.player('v2-dual-gold',self.gold)
        spec.commission_rate=97;spec.required_player_type=self.gold;spec.save()
        earnings=self.finish(order,[a,b])
        self.assertEqual([(e.gross_amount,e.commission_rate,e.net_amount) for e in earnings],[(500,16,420),(500,16,420)])
