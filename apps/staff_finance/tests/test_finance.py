import io
import uuid
from decimal import Decimal
from PIL import Image
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from apps.accounts.models import ClientProfile
from apps.catalog.models import Package, PlayerType
from apps.orders.models import Order
from apps.players.models import Player
from apps.staff_console.models import Operation, StaffAccount
from apps.wallet.models import ClientWallet, ClientWalletLedger

BOSS_URL = '/staff/api/finance/boss-adjustments/'
FINE_URL = '/staff/api/finance/player-fines/'
PERMISSIONS = ['staff_console.access_console', 'staff_console.credit_boss', 'staff_console.debit_boss', 'staff_console.fine_player']

class FinanceFixture:
    def setUp(self):
        self.actor = get_user_model().objects.create_user(username='finance-operator')
        self.account = StaffAccount.objects.create(user=self.actor, display_name='合成客服', permissions=PERMISSIONS)
        self.client = Client()
        self.client.force_login(self.actor)
        self.boss = get_user_model().objects.create_user(username='synthetic-boss')
        self.profile = ClientProfile.objects.create(user=self.boss, nickname='合成老板', openid='synthetic-openid')
        self.wallet, _ = ClientWallet.objects.get_or_create(profile=self.profile)
        self.wallet.balance = Decimal('10.00')
        self.wallet.save(update_fields=['balance'])
        self.package = Package.objects.create(name='合成服务', base_price=10)
        self.order = Order.objects.create(order_no='SYNTHETICORDER001', boss_user=self.boss, boss_wechat='synthetic', package=self.package, required_players=1)
        self.player_type = PlayerType.objects.create(name='合成类型', priority=1000)
        self.player = Player.objects.create(name='合成陪玩', player_type=self.player_type)

    def screenshot(self, purpose='credit_boss', client=None, actor=None):
        data = io.BytesIO()
        Image.new('RGB', (4, 4), (1, 2, 3)).save(data, format='PNG')
        response = (client or self.client).post('/staff/api/evidence/', {'purpose': purpose, 'file': SimpleUploadedFile('synthetic.png', data.getvalue(), content_type='image/png')}, HTTP_X_STAFF_ACTOR=str((actor or self.actor).pk))
        self.assertEqual(response.status_code, 201)
        return response.json()['data']['id']

    def boss_payload(self, **changes):
        payload = {'operation_id': str(uuid.uuid4()), 'boss_profile_id': self.profile.pk, 'direction': 'credit', 'diamonds': '12.3', 'reason': '合成人工核对', 'evidence_ids': [self.screenshot()], 'external_receipt_no': 'SYNTHETIC-RECEIPT-001', 'order_no': self.order.order_no}
        payload.update(changes)
        return payload

    def post(self, url, payload, client=None, actor=None):
        return (client or self.client).post(url, payload, content_type='application/json', HTTP_X_STAFF_ACTOR=str((actor or self.actor).pk))

class BossTests(FinanceFixture, TestCase):
    def test_credit_exact_yuan_ledger_diamonds_and_distinct_vouchers(self):
        from apps.payments.models import Payment
        payload = self.boss_payload()
        response = self.post(BOSS_URL, payload)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()['data']
        entry = ClientWalletLedger.objects.get(pk=result['ledger_id'])
        self.wallet.refresh_from_db()
        self.assertEqual(entry.amount, Decimal('1.23'))
        self.assertEqual(self.wallet.balance, Decimal('11.23'))
        self.assertEqual(entry.operator_id, self.actor.pk)
        self.assertEqual(entry.reference_type, 'manual')
        self.assertEqual(entry.note, payload['reason'])
        self.assertEqual(result['balance_before_diamonds'], '100.0')
        self.assertEqual(result['balance_after_diamonds'], '112.3')
        self.assertEqual(result['delta_diamonds'], '12.3')
        operation = Operation.objects.get(pk=payload['operation_id'])
        self.assertEqual(operation.action, 'finance.credit_boss')
        self.assertEqual(operation.external_receipt_no, payload['external_receipt_no'])
        self.assertEqual(operation.order_no, payload['order_no'])
        self.assertEqual(operation.evidence.count(), 1)
        self.assertEqual(Payment.objects.count(), 0)

    def test_debit_uses_separate_permission_and_negative_yuan(self):
        payload = self.boss_payload(direction='debit', evidence_ids=[self.screenshot('debit_boss')])
        response = self.post(BOSS_URL, payload)
        self.assertEqual(response.status_code, 200, response.content)
        entry = ClientWalletLedger.objects.get(pk=response.json()['data']['ledger_id'])
        self.assertEqual(entry.amount, Decimal('-1.23'))
        self.assertEqual(response.json()['data']['delta_diamonds'], '-12.3')
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('8.77'))
        self.account.permissions = ['staff_console.access_console', 'staff_console.credit_boss']
        self.account.save()
        payload['operation_id'] = str(uuid.uuid4())
        self.assertEqual(self.post(BOSS_URL, payload).status_code, 403)

    def test_decimal_strings_reject_noncanonical_precision_special_and_range(self):
        payload = self.boss_payload()
        invalid = [12.3, 1, True, None, '', '0', '0.0', '-1', '+1', '1e2', 'NaN', 'Infinity', '1.00', '0.01', ' 1', '1 ', '1' * 200, '100000000000.0']
        for value in invalid:
            with self.subTest(value=value):
                payload['diamonds'] = value
                response = self.post(BOSS_URL, payload)
                self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(ClientWalletLedger.objects.count(), 0)
        self.assertEqual(Operation.objects.count(), 0)

    def test_credit_balance_overflow_is_explicit_rejection(self):
        ClientWallet.objects.filter(pk=self.wallet.pk).update(balance=Decimal('9999999999.99'))
        response = self.post(BOSS_URL, self.boss_payload())
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()['error']['code'], 'amount_out_of_range')
        self.assertEqual(ClientWalletLedger.objects.count(), 0)

    def test_required_vouchers_reason_and_identifier_shape(self):
        original = self.boss_payload()
        changes = [{'evidence_ids': []}, {'evidence_ids': 'wrong'}, {'external_receipt_no': ''}, {'external_receipt_no': ' padded '}, {'external_receipt_no': 'x'*129}, {'order_no': ''}, {'order_no': 'x'*21}, {'reason': ' '}, {'reason': 'x'*501}, {'boss_profile_id': True}, {'boss_profile_id': '1e0'}, {'operation_id': original['operation_id'].upper()}]
        for fields in changes:
            with self.subTest(fields=fields):
                payload = dict(original, **fields)
                self.assertEqual(self.post(BOSS_URL, payload).status_code, 400)
        self.assertEqual(ClientWalletLedger.objects.count(), 0)

    def test_order_must_exist_and_belong_to_boss_and_be_mini_program(self):
        payload = self.boss_payload()
        for number in ['DOESNOTEXIST', self.order.order_no]:
            if number == self.order.order_no:
                other = get_user_model().objects.create_user(username='different-boss')
                Order.objects.filter(pk=self.order.pk).update(boss_user=other)
            with self.subTest(number=number):
                response = self.post(BOSS_URL, dict(payload, order_no=number))
                self.assertEqual(response.status_code, 400, response.content)
        Order.objects.filter(pk=self.order.pk).update(boss_user=self.boss, source=Order.SOURCE_STAFF)
        self.assertEqual(self.post(BOSS_URL, payload).status_code, 400)
        self.assertEqual(ClientWalletLedger.objects.count(), 0)

    def test_missing_boss_is_explicit_not_found(self):
        self.assertEqual(self.post(BOSS_URL, self.boss_payload(boss_profile_id=9223372036854775807)).status_code, 404)

    def test_receipt_cannot_credit_again_under_new_uuid(self):
        payload = self.boss_payload()
        self.assertEqual(self.post(BOSS_URL, payload).status_code, 200)
        duplicate = dict(payload, operation_id=str(uuid.uuid4()))
        response = self.post(BOSS_URL, duplicate)
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()['error']['code'], 'receipt_conflict')
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('11.23'))
        self.assertEqual(ClientWalletLedger.objects.count(), 1)
        self.assertEqual(Operation.objects.count(), 1)

    def test_original_uuid_only_replays_same_actor_same_payload(self):
        payload = self.boss_payload()
        first = self.post(BOSS_URL, payload).json()['data']
        response = self.post(BOSS_URL, payload)
        self.assertTrue(response.json()['data']['replayed'])
        self.assertEqual(first['ledger_id'], response.json()['data']['ledger_id'])
        self.assertEqual(self.post(BOSS_URL, dict(payload, diamonds='12.4')).status_code, 409)
        other = get_user_model().objects.create_user(username='other-finance')
        StaffAccount.objects.create(user=other, display_name='另一个合成客服', permissions=PERMISSIONS)
        client = Client(); client.force_login(other)
        self.assertEqual(self.post(BOSS_URL, payload, client, other).status_code, 409)
        restored = self.client.get('/staff/api/operations/' + payload['operation_id'] + '/').json()['data']
        self.assertEqual(restored['result']['ledger_id'], first['ledger_id'])
        self.assertEqual(restored['actor_id'], self.actor.pk)
        self.assertEqual(ClientWalletLedger.objects.count(), 1)

    def test_receipt_can_link_one_debit_but_never_repeated_debit(self):
        payload = self.boss_payload(direction='debit', evidence_ids=[self.screenshot('debit_boss')])
        self.assertEqual(self.post(BOSS_URL, payload).status_code, 200)
        self.assertEqual(self.post(BOSS_URL, dict(payload, operation_id=str(uuid.uuid4()))).status_code, 409)
        self.assertEqual(ClientWalletLedger.objects.count(), 1)


class FineTests(FinanceFixture, TestCase):
    def fine_payload(self, **changes):
        payload = {'operation_id': str(uuid.uuid4()), 'player_id': self.player.pk, 'fish_amount': '7.25', 'reason': '合成鱼干处罚', 'order_no': '', 'evidence_ids': []}
        payload.update(changes)
        return payload

    def test_fine_uses_available_then_debt_never_pending_or_exchange(self):
        from apps.earnings.models import PlayerWallet, WalletAdjustment, WalletLedger
        wallet = PlayerWallet.objects.create(player=self.player, available_balance=Decimal('3.00'), pending_balance=Decimal('9.50'), debt_balance=Decimal('1.00'), withdrawing_balance=Decimal('2.00'), withdrawn_total=Decimal('4.00'))
        response = self.post(FINE_URL, self.fine_payload())
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()['data']
        adjustment = WalletAdjustment.objects.get(pk=data['adjustment_id'])
        wallet.refresh_from_db()
        self.assertEqual(adjustment.amount, Decimal('7.25'))
        self.assertEqual(adjustment.created_by_id, self.actor.pk)
        self.assertEqual(wallet.available_balance, Decimal('0.00'))
        self.assertEqual(wallet.debt_balance, Decimal('5.25'))
        self.assertEqual(wallet.pending_balance, Decimal('9.50'))
        self.assertEqual(wallet.withdrawing_balance, Decimal('2.00'))
        self.assertEqual(wallet.withdrawn_total, Decimal('4.00'))
        entries = WalletLedger.objects.filter(pk__in=data['ledger_ids']).order_by('bucket')
        self.assertEqual(list(entries.values_list('bucket', 'delta')), [('available', Decimal('-3.00')), ('debt', Decimal('4.25'))])
        self.assertEqual(data['before']['available_balance'], '3.00')
        self.assertEqual(data['after']['debt_balance'], '5.25')
        operation = Operation.objects.get(pk=data['operation_id'])
        self.assertEqual(operation.before, data['before'])
        self.assertEqual(operation.after, data['after'])
        self.assertEqual(operation.action, 'finance.fine_player')

    def test_fish_amount_and_reason_strict_range_no_rounding(self):
        from apps.earnings.models import WalletAdjustment
        invalid = [1, True, None, '', '0', '-1', '1e2', 'NaN', 'Infinity', '1.001', ' 1', '1'*200, '10000000000.00']
        for value in invalid:
            with self.subTest(value=value):
                self.assertEqual(self.post(FINE_URL, self.fine_payload(fish_amount=value)).status_code, 400)
        for value in ['', ' ', 'x'*501]:
            self.assertEqual(self.post(FINE_URL, self.fine_payload(reason=value)).status_code, 400)
        self.assertEqual(WalletAdjustment.objects.count(), 0)
        self.assertEqual(Operation.objects.count(), 0)

    def test_fine_debt_overflow_is_explicit_rejection(self):
        from apps.earnings.models import PlayerWallet, WalletAdjustment
        PlayerWallet.objects.create(player=self.player, debt_balance=Decimal('9999999999.99'))
        response = self.post(FINE_URL, self.fine_payload())
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()['error']['code'], 'amount_out_of_range')
        self.assertEqual(WalletAdjustment.objects.count(), 0)

    def test_fine_optional_order_rejects_unrelated_and_links_historical_member(self):
        from apps.orders.models import OrderPlayer
        from apps.earnings.models import WalletAdjustment
        for number in ['DOESNOTEXIST', self.order.order_no]:
            self.assertEqual(self.post(FINE_URL, self.fine_payload(order_no=number)).status_code, 400)
        member = OrderPlayer.objects.create(order=self.order, player=self.player)
        OrderPlayer.all_objects.filter(pk=member.pk).update(is_active=False)
        payload = self.fine_payload(order_no=self.order.order_no, evidence_ids=[self.screenshot('fine_player')])
        response = self.post(FINE_URL, payload)
        self.assertEqual(response.status_code, 200, response.content)
        adjustment = WalletAdjustment.objects.get(pk=response.json()['data']['adjustment_id'])
        self.assertEqual(adjustment.order_id, self.order.pk)
        operation = Operation.objects.get(pk=payload['operation_id'])
        self.assertEqual(operation.order_no, self.order.order_no)
        self.assertEqual(operation.evidence.count(), 1)
        self.assertEqual(adjustment.evidence_url, '')

    def test_missing_player_is_explicit_not_found(self):
        self.assertEqual(self.post(FINE_URL, self.fine_payload(player_id=9223372036854775807)).status_code, 404)


class QueryTests(FinanceFixture, TestCase):
    def test_boss_search_paginates_clientprofile_ids_and_exact_diamonds_without_writes(self):
        for i in range(26):
            user = get_user_model().objects.create_user(username='query-boss-%02d' % i)
            ClientProfile.objects.create(user=user, nickname='分页老板%02d' % i, openid='query-openid-%02d' % i)
        response = self.client.get('/staff/api/finance/bosses/?q=分页老板&page=2')
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual((data['page'], data['pages'], data['count']), (2, 2, 26))
        self.assertEqual(len(data['results']), 1)
        target = ClientProfile.objects.get(nickname='分页老板25')
        self.assertEqual(data['results'][0], {'id': target.pk, 'nickname': target.nickname, 'diamonds': '0.0'})
        result = self.client.get('/staff/api/finance/bosses/?q=合成老板').json()['data']['results'][0]
        self.assertEqual(result, {'id': self.profile.pk, 'nickname': self.profile.nickname, 'diamonds': '100.0'})
        self.assertEqual(ClientWallet.objects.count(), 1)

    def test_player_search_paginates_raw_fish_and_debt_without_writes(self):
        from apps.earnings.models import PlayerWallet
        PlayerWallet.objects.create(player=self.player, available_balance=Decimal('3.25'), debt_balance=Decimal('2.50'))
        for i in range(26):
            Player.objects.create(name='分页陪玩%02d' % i, player_type=self.player_type)
        response = self.client.get('/staff/api/finance/players/?q=分页陪玩&page=2')
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual((data['page'], data['pages'], data['count']), (2, 2, 26))
        self.assertEqual(len(data['results']), 1)
        target = Player.objects.get(name='分页陪玩25')
        self.assertEqual(data['results'][0], {'id': target.pk, 'name': target.name, 'available_fish': '0.00', 'debt_fish': '0.00'})
        data = self.client.get('/staff/api/finance/players/?q=合成陪玩').json()['data']['results'][0]
        self.assertEqual(data['available_fish'], '3.25')
        self.assertEqual(data['debt_fish'], '2.50')
        self.assertEqual(PlayerWallet.objects.count(), 1)
