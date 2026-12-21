"""Owner-only display provenance; all wages use the unchanged ledger services."""
import json
from decimal import Decimal
from django.test import Client, TransactionTestCase
from django.contrib.auth import get_user_model
from apps.dispatch.tests.test_commission_preview import CommissionFixtures
from apps.earnings.models import PlayerEarning
from apps.orders.models import Order


class CommissionDisplayTests(CommissionFixtures, TransactionTestCase):
    def earning(self):
        data = self.payload()
        quote = self.quoted(data)
        response = self.post('orders', self.submission(data, quote))
        self.assertEqual(response.status_code, 201, response.content)
        order = Order.objects.get(order_no=response.json()['order_no'])
        earning, = self.finish(order)
        return earning

    def dto(self, earning):
        from rest_framework.test import APIClient
        # The inherited synthetic harness disables mini-program authenticators;
        # bind only this API fixture, not the real staff Session/CSRF path.
        client = APIClient()
        client.force_authenticate(earning.player.user)
        response = client.get('/api/player/earnings/settlements')
        self.assertEqual(response.status_code, 200, response.content)
        return next(row for row in response.json()['results'] if row['id'] == earning.pk)

    def test_owner_rates_zero_full_and_decimal_keep_numeric_amount_contract(self):
        for rate in ('0.00', '25.00', '100.00', '16.25'):
            with self.subTest(rate=rate):
                self.spec.commission_rate = Decimal(rate)
                self.spec.save(update_fields=['commission_rate'])
                earning = self.earning()
                before = PlayerEarning.objects.filter(pk=earning.pk).values().get()
                dto = self.dto(earning)
                self.assertEqual(Decimal(str(dto['commission_rate'])), Decimal(rate))
                self.assertEqual(dto['commission_rate_source'], 'purchase_snapshot')
                self.assertEqual(PlayerEarning.objects.filter(pk=earning.pk).values().get(), before)

    def test_override_existing_at_accrual_is_reliably_labelled_adjusted(self):
        from apps.earnings.models import OrderCommissionOverride
        data = self.payload()
        response = self.post('orders', self.submission(data, self.quoted(data)))
        self.assertEqual(response.status_code, 201, response.content)
        order = Order.objects.get(order_no=response.json()['order_no'])
        OrderCommissionOverride.objects.create(order=order, commission_rate=25,
            created_by=self.actor, reason='合成完单前确证覆盖')
        earning, = self.finish(order)
        self.assertEqual(earning.commission_rate, 25)
        self.assertEqual(self.dto(earning)['commission_rate_source'], 'order_adjustment')

    def test_owner_api_cannot_query_another_players_wage_or_expose_it_to_boss(self):
        from rest_framework.test import APIClient
        from apps.players.models import Player
        earning = self.earning()
        other_user = get_user_model().objects.create_user(username='display-other-player')
        Player.objects.create(user=other_user, name='其他陪玩', player_type=self.high,
            status=Player.STATUS_APPROVED, is_online=True)
        other = APIClient()
        other.force_authenticate(other_user)
        response = other.get('/api/player/earnings/settlements', {'player_id': earning.player_id,
            'user_id': earning.player.user_id})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()['count'], response.json()['results']), (0, []))
        boss = get_user_model().objects.create_user(username='display-not-player')
        other.force_authenticate(boss)
        self.assertEqual(other.get('/api/player/earnings/settlements').status_code, 403)
        self.assertEqual(APIClient().get('/api/player/earnings/settlements').status_code, 403)
        pending_data = self.payload()
        pending = self.post('orders', self.submission(pending_data, self.quoted(pending_data)))
        self.assertEqual(pending.status_code, 201, pending.content)
        other.force_authenticate(other_user)
        public = other.get('/api/player/available-orders')
        self.assertEqual(public.status_code, 200, public.content)
        self.assertIn(pending.json()['order_no'], public.content.decode())
        # The unchanged hall serializer must not gain internal wage provenance.
        self.assertNotIn('commission_rate_source', public.content.decode())
        self.assertNotIn('settlement_preview', public.content.decode())

    def test_contradictory_purchase_snapshot_cannot_claim_original_rate(self):
        earning = self.earning()
        sources = earning.order.commission_sources_snapshot
        sources[0]['rate'] = '25.00'
        Order.objects.filter(pk=earning.order_id).update(commission_sources_snapshot=sources)
        self.assertEqual(self.dto(earning)['commission_rate_source'], 'settled')
        Order.objects.filter(pk=earning.order_id).update(commission_sources_snapshot=[{'rate': 'unproven'}])
        self.assertEqual(self.dto(earning)['commission_rate_source'], 'settled')

    def test_list_prefetches_original_items_and_override_without_per_card_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from rest_framework.test import APIClient
        from apps.orders import services
        first = self.earning()
        for _ in range(2):
            payload = self.payload()
            response = self.post('orders', self.submission(payload, self.quoted(payload)))
            self.assertEqual(response.status_code, 201, response.content)
            order = Order.objects.get(order_no=response.json()['order_no'])
            order = services.grab_order(order.order_no, first.player)
            order = services.start_timer(order, first.player)
            services.complete_order(order, first.player)
        Order.objects.update(spec_name_snapshot=None)
        api = APIClient()
        api.force_authenticate(first.player.user)
        with CaptureQueriesContext(connection) as queries:
            response = api.get('/api/player/earnings/settlements')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(response.json()['results']), 3)
        self.assertTrue(all(row['spec_name'] == self.spec.name for row in response.json()['results']))
        override_reads = [q['sql'] for q in queries if 'order_commission_overrides' in q['sql']]
        item_reads = [q['sql'] for q in queries if 'order_items' in q['sql']]
        self.assertLessEqual(len(override_reads), 1, override_reads)
        self.assertLessEqual(len(item_reads), 1, item_reads)

    def test_missing_order_spec_uses_only_saved_item_names_then_empty_history(self):
        earning = self.earning()
        original = self.spec.name
        Order.objects.filter(pk=earning.order_id).update(spec_name_snapshot=None)
        self.spec.name = '不能从当前目录补造历史'
        self.spec.save(update_fields=['name'])
        self.assertEqual(self.dto(earning)['spec_name'], original)
        earning.order.items.update(spec_name='', spec_display_name='不完整展示简称')
        self.assertEqual(self.dto(earning)['spec_name'], '')
        Order.objects.filter(pk=earning.order_id).update(commission_policy='legacy',
            commission_rate_snapshot=None, commission_sources_snapshot=[])
        history = self.dto(earning)
        self.assertEqual((history['commission_rate_source'], history['commission_rate_source_label']),
            ('settled', '本单结算费率'))

    def test_surcharge_real_checkout_completion_has_its_own_rate_label(self):
        from django.test import override_settings
        from apps.accounts.models import ClientProfile
        from apps.wallet.models import ClientWallet
        from apps.orders.checkout import quote_order
        from apps.orders.duration_services import create_order
        from apps.orders.checkout_payment import pay
        from apps.earnings.models import OrderCommissionOverride
        boss = get_user_model().objects.create_user(username='display-surcharge-boss')
        profile, _ = ClientProfile.objects.get_or_create(user=boss,
            defaults={'openid': 'display-surcharge-synthetic'})
        ClientWallet.objects.update_or_create(profile=profile, defaults={'balance': Decimal('1000')})
        with override_settings(ORDER_SURCHARGE_ENABLED=True, ORDER_SURCHARGE_CHECKOUT_READY=True,
                SHARED_SPEND_PLATFORM_APPROVED=True):
            data = {'package_id': self.package.pk, 'spec_id': self.spec.pk, 'quantity': 1,
                'boss_wechat': 'synthetic-only', 'surcharge_diamonds': 40}
            quote = quote_order(data)
            data.update(quote_version=quote['quote_version'], idempotency_key='display-surcharge')
            order = create_order(data, user=boss, skip_content_security=True)
            pay(order.order_no, boss)
            order.refresh_from_db()
            wages = self.finish(order)
        surcharge, = [w for w in wages if w.source == PlayerEarning.SOURCE_SURCHARGE]
        OrderCommissionOverride.objects.create(order=order, commission_rate=25,
            reason='不得把加价标成原单调整', created_by=self.actor)
        data = self.dto(surcharge)
        self.assertEqual((data['commission_rate_source'], data['commission_rate_source_label']),
            ('surcharge', '加价结算费率'))
        self.assertEqual((surcharge.commission_rate, surcharge.gross_amount,
            surcharge.commission_amount, surcharge.net_amount), (25, 40, 10, 30))

    def test_override_is_labelled_only_when_actual_wage_has_been_recalculated(self):
        from apps.earnings.models import OrderCommissionOverride, WalletLedger
        from apps.earnings.settlements import recalculate_pending_order_earnings
        earning = self.earning()
        override = OrderCommissionOverride.objects.create(order=earning.order,
            commission_rate=Decimal('0.00'), reason='合成合法覆盖', created_by=self.actor)
        before = PlayerEarning.objects.filter(pk=earning.pk).values().get()
        unsynced = self.dto(earning)
        self.assertEqual(unsynced['commission_rate_source'], 'purchase_snapshot')
        self.assertEqual(PlayerEarning.objects.filter(pk=earning.pk).values().get(), before)
        recalculate_pending_order_earnings(earning.order, operator=self.actor)
        adjusted = self.dto(earning)
        self.assertEqual((adjusted['commission_rate_source'], adjusted['commission_rate_source_label']),
            ('order_adjustment', '订单调整费率'))
        self.assertEqual(Decimal(str(adjusted['commission_rate'])), Decimal('0'))
        self.assertEqual(Decimal(str(adjusted['net_amount'])), Decimal('1000'))
        self.assertEqual(WalletLedger.objects.filter(entry_type=WalletLedger.TYPE_EARNING_ADJUSTED,
            reference_type='earning', reference_id=earning.pk).count(), 1)
        override.commission_rate = Decimal('25')
        override.save(update_fields=['commission_rate', 'updated_at'])
        # A later override is not evidence that this existing zero-rate wage has
        # been repriced. It is neither the original purchase rate nor new 25%.
        self.assertEqual(self.dto(earning)['commission_rate_source'], 'settled')

    def test_owner_get_uses_original_spec_and_purchase_rate_without_repricing(self):
        earning = self.earning()
        before = PlayerEarning.objects.filter(pk=earning.pk).values().get()
        original_spec_name = self.spec.name
        self.spec.name = '目录后改名不得冒充购买规格'
        self.spec.commission_rate = Decimal('99')
        self.spec.save(update_fields=['name', 'commission_rate'])
        data = self.dto(earning)
        print('COMMISSION_OWNER_DTO ' + json.dumps(data, ensure_ascii=False))
        self.assertEqual(data.get('spec_name'), original_spec_name)
        self.assertEqual(data.get('commission_rate_source'), 'purchase_snapshot')
        self.assertEqual(data.get('commission_rate_source_label'), '下单时费率')
        self.assertEqual(tuple(Decimal(str(data[key])) for key in (
            'gross_amount', 'commission_rate', 'commission_amount', 'net_amount')),
            (Decimal('1000'), Decimal('16'), Decimal('160'), Decimal('840')))
        self.assertEqual(data['status'], 'pending')
        self.assertEqual(PlayerEarning.objects.filter(pk=earning.pk).values().get(), before)
