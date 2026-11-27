"""Staff catalogue commission: real HTTP, synthetic PostgreSQL and ledger."""
import json
import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext

from apps.catalog.models import Package, PackageSpec, PlayerType
from apps.dispatch.models import Customer
from apps.earnings.models import PlayerEarning, PlayerWallet, WalletLedger
from apps.orders.models import Order
from apps.orders import services
from apps.players.models import Player
from apps.staff_console.models import StaffAccount


class CommissionFixtures:
    def setUp(self):
        self.actor = get_user_model().objects.create_user(
            username='commission-staff', password='synthetic-commission-password')
        self.account = StaffAccount.objects.create(user=self.actor, display_name='合成客服',
            permissions=['staff_console.access_console', 'dispatch.use_console'])
        self.client = Client(enforce_csrf_checks=True)
        self.client.get('/staff/login/')
        response = self.client.post('/staff/login/', {
            'username': self.actor.username, 'password': 'synthetic-commission-password',
            'csrfmiddlewaretoken': self.client.cookies['csrftoken'].value})
        self.assertEqual(response.status_code, 302, response.content)
        self.low = PlayerType.objects.create(name='购买娱乐档', priority=1)
        self.high = PlayerType.objects.create(name='实际高档', priority=9)
        self.package = Package.objects.create(name='完整普通商品', base_price=50, player_count=1,
            commission_rate=Decimal('25.00'))
        self.spec = PackageSpec.objects.create(package=self.package, name='六套五弹+完整娱乐规格',
            short_name='简称不能代替购买全名', price=50, required_player_type=self.low,
            commission_rate=Decimal('16.00'))
        self.customer = Customer.objects.create(nickname='合成线下老板', created_by=self.actor)

    def post(self, path, data, client=None, actor=None):
        client = client or self.client
        return client.post('/staff/api/dispatch/' + path + '/', json.dumps(data),
            content_type='application/json', HTTP_X_STAFF_ACTOR=str((actor or self.actor).pk),
            HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)

    def payload(self, **extra):
        return dict(customer_ref='customer:' + str(self.customer.pk), package_id=self.package.pk,
            spec_id=self.spec.pk, hours=2, **extra)

    def quoted(self, data):
        response = self.post('quote', data)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def submission(self, data, quote):
        return dict(data, quote_version=quote['quote_version'], received=True,
            receipt_note='合成线下已核实，不代表真实收款', request_key=str(uuid.uuid4()))

    def finish(self, order, count=1):
        players = []
        for index in range(count):
            name = 'commission-player-' + str(order.pk) + '-' + str(index)
            player = Player.objects.create(user=get_user_model().objects.create_user(username=name),
                name=name, player_type=self.high, status=Player.STATUS_APPROVED, is_online=True)
            players.append(player)
            order = services.grab_order(order.order_no, player)
        order = services.start_timer(order, players[0])
        for player in players:
            order = services.complete_order(order, player)
        self.assertEqual(order.status, Order.STATUS_COMPLETED)
        return list(PlayerEarning.objects.filter(order=order).order_by('id'))


class DispatchCommissionTests(CommissionFixtures, TestCase):
    def test_all_legal_rates_and_original_multiplayer_tail_match_real_wages(self):
        from decimal import ROUND_HALF_UP
        from apps.earnings.settlements import create_order_earnings
        from apps.dispatch.models import DispatchReceipt
        from apps.payments.models import Payment
        from apps.wallet.models import ClientWalletLedger
        expected_gross = {1: ['1000.10'], 2: ['500.05', '500.05'],
            3: ['333.37', '333.37', '333.36']}
        for rate in ('16.00', '25.00', '0.00', '100.00', '16.25'):
            for count in (1, 2, 3):
                with self.subTest(rate=rate, players=count):
                    self.package.player_count = count
                    self.package.save(update_fields=['player_count'])
                    self.spec.price = 100.01
                    self.spec.commission_rate = Decimal(rate)
                    self.spec.save(update_fields=['price', 'commission_rate'])
                    data = self.payload()
                    data['hours'] = 1
                    quote = self.quoted(data)
                    preview = quote['settlement_preview']
                    self.assertEqual(quote['total_amount_yuan'], '100.01')
                    self.assertEqual([s['gross_fish'] for s in preview['slots']], expected_gross[count])
                    self.assertEqual([s['commission_rate'] for s in preview['slots']], [rate] * count)
                    expected = []
                    for amount in expected_gross[count]:
                        gross = Decimal(amount)
                        fee = (gross * Decimal(rate) / 100).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
                        expected.append((gross, Decimal(rate), fee, gross - fee))
                    self.assertEqual(tuple(Decimal(preview[k]) for k in (
                        'gross_fish', 'commission_fish', 'net_fish')),
                        tuple(sum((row[i] for row in expected), Decimal('0')) for i in (0, 2, 3)))
                    response = self.post('orders', self.submission(data, quote))
                    self.assertEqual(response.status_code, 201, response.content)
                    order = Order.objects.get(order_no=response.json()['order_no'])
                    self.spec.commission_rate = Decimal('99')
                    self.spec.save(update_fields=['commission_rate'])
                    wages = self.finish(order, count)
                    self.assertEqual([(w.gross_amount, w.commission_rate, w.commission_amount, w.net_amount)
                        for w in wages], expected)
                    before = WalletLedger.objects.count()
                    create_order_earnings(order)
                    self.assertEqual(WalletLedger.objects.count(), before)
                    for wage in wages:
                        self.assertEqual(PlayerWallet.objects.get(player=wage.player).pending_balance, wage.net_amount)
                        self.assertEqual(WalletLedger.objects.get(reference_type='earning', reference_id=wage.pk).delta,
                            wage.net_amount)
                    self.assertTrue(DispatchReceipt.objects.filter(order=order).exists())
        self.assertFalse(Payment.objects.exists())
        self.assertFalse(ClientWalletLedger.objects.exists())

    def test_no_spec_uses_explicit_package_zero_rate_and_version(self):
        self.spec.delete()
        self.package.commission_rate = Decimal('0')
        self.package.save(update_fields=['commission_rate'])
        data = self.payload()
        data.pop('spec_id')
        quote = self.quoted(data)
        self.assertEqual(quote['purchase_summary']['spec_name'], '')
        self.assertEqual(quote['settlement_preview']['slots'][0]['spec_id'], None)
        self.assertEqual(quote['settlement_preview']['slots'][0]['commission_rate'], '0.00')
        self.package.commission_rate = Decimal('16.25')
        self.package.save(update_fields=['commission_rate'])
        submission = self.submission(data, quote)
        self.assertEqual(self.post('orders', submission).status_code, 409)
        self.assertFalse(Order.objects.exists())
        fresh = self.quoted(data)
        submission['quote_version'] = fresh['quote_version']
        response = self.post('orders', submission)
        self.assertEqual(response.status_code, 201, response.content)
        order = Order.objects.get(order_no=response.json()['order_no'])
        self.assertEqual(order.commission_rate_snapshot, Decimal('16.25'))
        wage, = self.finish(order)
        self.assertEqual((wage.commission_amount, wage.net_amount), (Decimal('162.50'), Decimal('837.50')))

    def test_quote_binds_complete_purchase_identity_name_and_type_not_only_total(self):
        data = self.payload()
        for field, value in [('name', '目录后来改完整规格名'), ('required_player_type', self.high)]:
            with self.subTest(field=field):
                quote = self.quoted(data)
                setattr(self.spec, field, value)
                self.spec.save(update_fields=[field])
                self.assertEqual(self.post('orders', self.submission(data, quote)).status_code, 409)
                self.assertFalse(Order.objects.exists())
                self.assertEqual(self.quoted(data)['total_amount_yuan'], quote['total_amount_yuan'])
        other = PackageSpec.objects.create(package=self.package, name=self.spec.name, price=self.spec.price,
            commission_rate=self.spec.commission_rate, required_player_type=self.high)
        quote = self.quoted(data)
        changed = dict(data, spec_id=other.pk)
        self.assertEqual(self.post('orders', self.submission(changed, quote)).status_code, 409)
        self.assertFalse(Order.objects.exists())

    def test_boss_checkout_never_gets_staff_commission_fields(self):
        from rest_framework.test import APIClient
        boss = get_user_model().objects.create_user(username='preview-boss-no-disclosure')
        api = APIClient()
        api.force_authenticate(boss)
        response = api.post('/api/boss/order/quote', {'package_id': self.package.pk,
            'spec_id': self.spec.pk, 'quantity': 2, 'boss_wechat': 'synthetic-only'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn('purchase_summary', response.json())
        self.assertNotIn('settlement_preview', response.json())
        self.assertNotIn('commission_rate', response.json())
        # The pre-existing surcharge quote publicly carries its own fixed25
        # tariff. Do not remove or confuse that with the new ordinary preview.
        self.assertEqual(response.json()['surcharge']['commission_rate'], '25.00')

    def test_rate_only_change_invalidates_quote_without_any_partial_writes(self):
        from apps.accounts.models import ClientProfile
        from apps.dispatch.models import DispatchReceipt
        from apps.orders.models import OrderItem, OrderPlayer, OrderStatusLog
        from apps.payments.models import Payment
        from apps.staff_console.models import Operation
        from apps.wallet.models import ClientWalletLedger
        boss = get_user_model().objects.create_user(username='commission-auto-customer')
        ClientProfile.objects.get_or_create(user=boss, defaults={'openid': 'commission-synthetic-openid'})
        data = self.payload()
        data['customer_ref'] = 'user:' + str(boss.pk)
        quote = self.quoted(data)
        submission = self.submission(data, quote)
        models = (Order, OrderItem, OrderPlayer, OrderStatusLog, PlayerEarning, WalletLedger,
            DispatchReceipt, Payment, ClientWalletLedger, Operation, Customer)
        before = [model.objects.count() for model in models]
        self.spec.commission_rate = Decimal('25.00')
        self.spec.save(update_fields=['commission_rate'])
        response = self.post('orders', submission)
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual([model.objects.count() for model in models], before)
        fresh = self.quoted(data)
        self.assertEqual(fresh['total_amount_yuan'], quote['total_amount_yuan'])
        self.assertNotEqual(fresh['quote_version'], quote['quote_version'])
        self.assertEqual(fresh['settlement_preview']['commission_fish'], '250.00')
        # Same key is retained after the rejected first attempt; this is not a
        # second collection, a replacement key or another financial intent.
        submission['quote_version'] = fresh['quote_version']
        response = self.post('orders', submission)
        self.assertEqual(response.status_code, 201, response.content)
        order = Order.objects.get(order_no=response.json()['order_no'])
        self.assertEqual(order.commission_rate_snapshot, Decimal('25'))
        self.assertEqual((DispatchReceipt.objects.count(), Operation.objects.count()), (1, 1))

    def test_creation_rechecks_persisted_purchase_source_and_rate_before_receipt(self):
        from copy import deepcopy
        from unittest.mock import patch
        from apps.orders.duration_services import create_order as real_create
        from apps.dispatch.models import DispatchReceipt
        from apps.staff_console.models import Operation
        data = self.payload()
        quote = self.quoted(data)
        for field in ('source', 'rate', 'spec_name', 'amount'):
            with self.subTest(field=field):
                def drift(*args, **kwargs):
                    order = real_create(*args, **kwargs)
                    sources = deepcopy(order.commission_sources_snapshot)
                    sources[0]['spec_id'] += 1000
                    changed = {'source': {'commission_sources_snapshot': sources},
                        'rate': {'commission_rate_snapshot': Decimal('99')},
                        'spec_name': {'spec_name_snapshot': '不是确认的原规格'},
                        'amount': {'total_amount': Decimal('99')}}[field]
                    Order.objects.filter(pk=order.pk).update(**changed)
                    return order  # deliberately stale: check persisted state
                with patch('apps.orders.duration_services.create_order', side_effect=drift):
                    response = self.post('orders', self.submission(data, quote))
                self.assertEqual(response.status_code, 409, response.content)
                self.assertFalse(Order.objects.exists())
                self.assertFalse(DispatchReceipt.objects.exists())
                self.assertFalse(Operation.objects.exists())
                self.assertFalse(PlayerEarning.objects.exists())

    def test_quote_purchase_preview_matches_frozen_high_tier_completion(self):
        data = self.payload()
        with CaptureQueriesContext(connection) as captured:
            quote = self.quoted(data)
        self.assertFalse(any(q['sql'].lstrip().split()[0] in ('INSERT', 'UPDATE', 'DELETE')
            for q in captured), '预览不得持久化订单/成员/工资')
        print('COMMISSION_QUOTE_DTO ' + json.dumps(quote, ensure_ascii=False))
        self.assertEqual(quote.get('purchase_summary'), {
            'package_name': self.package.name, 'spec_name': self.spec.name})
        self.assertIn('settlement_preview', quote)
        preview = quote['settlement_preview']
        self.assertEqual(preview['schema_version'], 'staff-catalog-commission-v1')
        self.assertEqual(preview['policy'], 'product-spec-v1')
        self.assertEqual((preview['gross_fish'], preview['commission_fish'], preview['net_fish']),
            ('1000.00', '160.00', '840.00'))
        self.assertEqual(preview['slots'], [{
            'slot_index': 1, 'package_id': self.package.pk, 'spec_id': self.spec.pk,
            'spec_name': self.spec.name, 'player_id': None, 'player_name': '公开名额1',
            'commission_rate': '16.00', 'gross_fish': '1000.00',
            'commission_fish': '160.00', 'net_fish': '840.00'}])
        self.assertTrue(preview['allocation_note'])
        response = self.post('orders', self.submission(data, quote))
        self.assertEqual(response.status_code, 201, response.content)
        order = Order.objects.get(order_no=response.json()['order_no'])
        self.assertEqual(order.commission_rate_snapshot, Decimal('16'))
        self.spec.commission_rate = Decimal('99')
        self.spec.save(update_fields=['commission_rate'])
        earning, = self.finish(order)
        self.assertEqual((earning.commission_rate, earning.gross_amount,
            earning.commission_amount, earning.net_amount),
            (Decimal('16'), Decimal('1000'), Decimal('160'), Decimal('840')))
        self.assertEqual(PlayerWallet.objects.get(player=earning.player).pending_balance, Decimal('840'))
        self.assertEqual(WalletLedger.objects.get(reference_type='earning', reference_id=earning.pk).delta,
            Decimal('840'))
