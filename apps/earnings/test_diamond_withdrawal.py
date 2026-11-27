"""Contract v1 acceptance: real ORM/PostgreSQL, no payment transports."""
from decimal import Decimal
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import ClientProfile
from apps.catalog.models import Package, PlayerType
from apps.orders.models import Order
from apps.players.models import Player
from apps.wallet.models import ClientWallet, ClientWalletLedger, RechargeOrder
from .models import PlayerWallet, PlayerEarning, Withdrawal, WalletLedger

URL = '/api/player/earnings/withdrawals'


class DiamondFixtures:
    def setUp(self):
        self.actor = get_user_model().objects.create_user(username='diamond-player')
        self.profile = ClientProfile.objects.create(user=self.actor, openid='diamond-synthetic', nickname='diamond-player')
        self.kind = PlayerType.objects.create(name='diamond-type', priority=1)
        self.player = Player.objects.create(user=self.actor, name='diamond-player', player_type=self.kind, status='approved')
        self.wallet, _ = PlayerWallet.objects.get_or_create(player=self.player)
        self.wallet.available_balance = Decimal('20.75')
        self.wallet.save(update_fields=['available_balance'])
        self.client_wallet, _ = ClientWallet.objects.get_or_create(profile=self.profile)
        self.client_wallet.balance = Decimal('0.05')
        self.client_wallet.save(update_fields=['balance'])
        self.package = Package.objects.create(name='diamond-fixture', player_count=1, base_price=1)
        self.order = Order.objects.create(order_no='DIAMOND-FIXTURE', boss_user=self.actor, package=self.package,
            status=Order.STATUS_IN_PROGRESS, required_players=1, total_price_per_hour=1, total_amount=1)
        self.earning = PlayerEarning.objects.create(order=self.order, player=self.player,
            gross_amount='20.75', commission_rate=0, commission_amount=0, net_amount='20.75',
            status='available', available_amount='20.75', review_until=timezone.now(), available_at=timezone.now())
        self.api = APIClient()
        self.api.force_authenticate(self.actor)
        self.key = str(uuid.uuid4())

    def post(self, amount='12', key=None, **extra):
        return self.api.post(URL, dict(payment_method='diamonds', amount=amount,
            request_id=self.key if key is None else key, **extra), format='json')

    def balances(self):
        self.wallet.refresh_from_db(); self.client_wallet.refresh_from_db(); self.earning.refresh_from_db()
        return (self.wallet.available_balance, self.wallet.withdrawn_total,
            self.client_wallet.balance, self.earning.available_amount, self.earning.withdrawn_amount)


@override_settings(ROOT_URLCONF='config.urls')
class DiamondWithdrawalTests(DiamondFixtures, TestCase):
    def test_fractional_amount_is_rejected_without_rounding_or_writes(self):
        before = self.balances()
        response = self.post('1.90')
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(before, self.balances())
        self.assertFalse(Withdrawal.objects.exists())

    def test_direct_service_cannot_bypass_fresh_withdrawal_permission(self):
        from .diamond_withdrawals import exchange_fish_for_diamonds
        from rest_framework.exceptions import PermissionDenied
        Player.objects.filter(pk=self.player.pk).update(can_withdraw=False)
        before = self.balances()
        with self.assertRaises(PermissionDenied):
            exchange_fish_for_diamonds(actor=self.actor, player=self.player, amount=Decimal('12'), request_id=self.key)
        self.assertEqual(before, self.balances())
        self.assertFalse(Withdrawal.objects.exists())

    def test_request_id_requires_original_canonical_string(self):
        before = self.balances()
        bad = [None, '', ' '+self.key, self.key+' ', self.key.upper(), self.key.replace('-', ''), 123, True, [], {}, 'not-a-uuid']
        self.api.raise_request_exception = False
        for value in bad:
            with self.subTest(value=value):
                payload = {'payment_method':'diamonds', 'amount':'1'}
                if value is not None:
                    payload['request_id'] = value
                response = self.api.post(URL, payload, format='json')
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn('request_id', response.json())
        self.assertEqual(before, self.balances())
        self.assertFalse(Withdrawal.objects.exists())

    def test_original_key_replay_and_read_only_recovery_return_committed_snapshot(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        first = self.post()
        self.assertEqual(first.status_code, 201, first.data)
        before = self.balances()
        self.api.raise_request_exception = False
        replay = self.post()
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertEqual(first.json(), replay.json())
        with CaptureQueriesContext(connection) as queries:
            recovered = self.api.get(URL+'/diamond/'+self.key)
        self.assertEqual(recovered.status_code, 200, recovered.content)
        self.assertEqual(first.json(), recovered.json())
        self.assertFalse(any(q['sql'].lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')) for q in queries))
        self.assertEqual(self.post('13').status_code, 409)
        self.assertEqual(self.api.get(URL+'/diamond/'+str(uuid.uuid4())).status_code, 404)
        self.assertEqual(before, self.balances())
        self.assertEqual(Withdrawal.objects.count(), 1)

    def test_manual_cash_paths_cannot_create_fake_diamond_payouts(self):
        from .withdrawals import create_withdrawal
        from .payout_batches import mark_withdrawals_paid_batch
        from .payout_batch_admin_patch import BatchPayoutForm
        from rest_framework.exceptions import ValidationError
        self.assertNotIn('diamonds', dict(BatchPayoutForm().fields['payment_method'].choices))
        with self.assertRaises(ValidationError):
            create_withdrawal(self.player, Decimal('12'), 'diamonds', 'name', 'account')
        row = Withdrawal.objects.create(withdrawal_no='MANUAL-CASH', player=self.player, wallet=self.wallet,
            amount=12, status='pending_payment', payment_method='wechat', account_name='name', account_no='account')
        with self.assertRaises(ValidationError):
            mark_withdrawals_paid_batch([row.pk], payment_method='diamonds')

    def test_explicit_other_target_is_rejected(self):
        before = self.balances()
        response = self.post(target_profile_id=self.profile.pk+1)
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(before, self.balances())

    def test_integer_conversion_is_immediately_paid_with_fractional_balance_snapshot(self):
        response = self.post()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.balances(), (Decimal('8.75'), Decimal('12'), Decimal('1.25'), Decimal('8.75'), Decimal('12')))
        item = response.json()
        self.assertEqual((item['payment_method'], item['payment_method_text'], item['status'], item['status_text']),
            ('diamonds', '提现为钻石', 'paid', '已兑换'))
        self.assertEqual((item['request_id'], item['diamond_amount'], item['diamond_balance_after']), (self.key, 12, 12.5))
        self.assertEqual((item['target_profile_id'], item['actor_user_id']), (self.profile.pk, self.actor.pk))
        row = Withdrawal.objects.get(withdrawal_no=item['withdrawal_no'])
        self.assertIsNotNone(row.paid_at)
        self.assertIsNone(row.reviewed_by_id); self.assertIsNone(row.paid_by_id); self.assertIsNone(row.reviewed_at)
        self.assertEqual((row.account_name, row.account_no), ('', ''))
        self.assertEqual(row.allocations.get().amount, Decimal('12'))
        self.assertEqual(self.wallet.withdrawing_balance, 0)
        ledgers = WalletLedger.objects.filter(reference_id=row.withdrawal_no)
        self.assertEqual(set(ledgers.values_list('bucket', 'delta')), {('available', Decimal('-12')), ('withdrawn', Decimal('12'))})
        credit = ClientWalletLedger.objects.get(reference_id=row.withdrawal_no)
        self.assertEqual((credit.entry_type, credit.amount, credit.balance_after), ('fish_diamond_exchange', Decimal('1.20'), Decimal('1.25')))
        self.assertEqual((self.client_wallet.recharged_total, self.client_wallet.spent_total), (0, 0))
        self.profile.refresh_from_db(); self.assertEqual(self.profile.cumulative_consumption, 0)
        self.assertFalse(RechargeOrder.objects.exists())


@override_settings(ROOT_URLCONF='config.urls')
class DiamondRegressionTests(DiamondFixtures, TestCase):
    def test_capacity_overflow_is_business_rejection_with_no_partial_transfer(self):
        from .diamond_withdrawals import exchange_fish_for_diamonds
        from rest_framework.exceptions import ValidationError
        for target in ['client', 'withdrawn']:
            with self.subTest(target=target):
                ClientWallet.objects.filter(pk=self.client_wallet.pk).update(balance=Decimal('9999999999.99') if target == 'client' else Decimal('.05'))
                PlayerWallet.objects.filter(pk=self.wallet.pk).update(withdrawn_total=Decimal('9999999999.99') if target == 'withdrawn' else 0)
                before=self.balances()
                with self.assertRaises(ValidationError):
                    exchange_fish_for_diamonds(actor=self.actor,player=self.player,amount='1',request_id=self.key)
                self.assertEqual(before,self.balances()); self.assertFalse(Withdrawal.objects.exists())

    def test_staff_flag_does_not_bypass_player_account_ban(self):
        from .diamond_withdrawals import exchange_fish_for_diamonds
        from rest_framework.exceptions import APIException
        get_user_model().objects.filter(pk=self.actor.pk).update(is_staff=True)
        ClientProfile.objects.filter(pk=self.profile.pk).update(account_status='banned')
        with self.assertRaises(APIException):
            exchange_fish_for_diamonds(actor=self.actor,player=self.player,amount='1',request_id=self.key)
        self.assertFalse(Withdrawal.objects.exists())

    def test_real_admin_labels_exchange_and_actions_cannot_pay_or_refund_it(self):
        from django.test import Client
        self.assertEqual(self.post().status_code, 201)
        row=Withdrawal.objects.get(); before=self.balances()
        admin_user=get_user_model().objects.create_superuser('diamond-ui-admin',password='synthetic-unused')
        client=Client(); client.force_login(admin_user)
        page=client.get('/admin/earnings/withdrawal/'+str(row.pk)+'/change/')
        self.assertContains(page,'已兑换')
        for action in ['approve_selected','mark_paid_selected','reject_selected','mark_failed_selected']:
            response=client.post('/admin/earnings/withdrawal/',{'action':action,'_selected_action':row.pk,
                'confirm_batch_action':'1','payment_method':'wechat'})
            self.assertEqual(response.status_code,302,response.content)
            self.assertEqual(before,self.balances())
        row.refresh_from_db(); self.assertEqual((row.status,row.payment_method),('paid','diamonds'))

    def test_invalid_amounts_do_not_write(self):
        before = self.balances()
        for amount in ['0.1', '0', '-1', 'NaN', 'Infinity', '-Infinity', '21', '10000000000', '1.001', True, None]:
            with self.subTest(amount=amount):
                response = self.post(amount)
                self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(before, self.balances())
        self.assertFalse(Withdrawal.objects.exists())

    def test_minimum_one_leaves_fractional_fish_untouched(self):
        self.assertEqual(self.post('1').status_code, 201)
        self.assertEqual(self.balances(), tuple(Decimal(s) for s in ('19.75', '1', '.15', '19.75', '1')))

    def test_maximum_legal_integer_is_exact(self):
        maximum = Decimal('9999999999')
        PlayerWallet.objects.filter(pk=self.wallet.pk).update(available_balance=maximum)
        response = self.post(str(maximum))
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.json()['diamond_amount'], 9999999999)
        self.assertEqual(response.json()['diamond_balance_after'], 9999999999.5)
        self.assertEqual(self.balances()[:3], (Decimal(0), maximum, Decimal('999999999.95')))

    def test_balance_below_one_and_debt_are_rejected(self):
        PlayerWallet.objects.filter(pk=self.wallet.pk).update(available_balance=Decimal('.75'))
        self.assertEqual(self.post('1').status_code, 400)
        PlayerWallet.objects.filter(pk=self.wallet.pk).update(available_balance=20, debt_balance=1)
        self.assertEqual(self.post('1').status_code, 400)
        self.assertFalse(Withdrawal.objects.exists())

    def test_approved_active_and_not_restricted_required_by_direct_service(self):
        from .diamond_withdrawals import exchange_fish_for_diamonds
        from rest_framework.exceptions import APIException
        def attempt():
            return exchange_fish_for_diamonds(actor=self.actor, player=self.player, amount='1', request_id=self.key)
        for player_status in ['pending', 'rejected', 'disabled']:
            Player.objects.filter(pk=self.player.pk).update(status=player_status)
            with self.assertRaises(APIException): attempt()
        Player.objects.filter(pk=self.player.pk).update(status='approved')
        get_user_model().objects.filter(pk=self.actor.pk).update(is_active=False)
        with self.assertRaises(APIException): attempt()
        get_user_model().objects.filter(pk=self.actor.pk).update(is_active=True)
        for status in ['banned', 'suspended']:
            ClientProfile.objects.filter(pk=self.profile.pk).update(account_status=status)
            with self.assertRaises(APIException): attempt()
        self.assertFalse(Withdrawal.objects.exists())

    def test_unreviewed_and_frozen_earnings_are_not_released_or_allocated(self):
        PlayerWallet.objects.filter(pk=self.wallet.pk).update(available_balance=0, pending_balance=Decimal('20.75'))
        PlayerEarning.objects.filter(pk=self.earning.pk).update(status='pending', available_amount=0)
        self.assertEqual(self.post('1').status_code, 400)
        self.earning.refresh_from_db(); self.assertEqual(self.earning.status, 'pending')
        PlayerEarning.objects.filter(pk=self.earning.pk).update(status='frozen')
        self.assertEqual(self.post('1').status_code, 400)
        self.earning.refresh_from_db(); self.assertEqual(self.earning.status, 'frozen')
        self.assertFalse(Withdrawal.objects.exists())

    def test_different_actor_key_cannot_disclose_or_reuse_receipt(self):
        first = self.post(); self.assertEqual(first.status_code, 201)
        other = get_user_model().objects.create_user(username='diamond-other')
        ClientProfile.objects.create(user=other, openid='diamond-other')
        Player.objects.create(user=other, name='diamond-other', player_type=self.kind, status='approved')
        self.api.force_authenticate(other)
        response = self.post()
        self.assertEqual(response.status_code, 409, response.data)
        self.assertNotIn(first.json()['withdrawal_no'], str(response.data))
        self.assertEqual(self.api.get(URL+'/diamond/'+self.key).status_code, 404)
        self.assertEqual(Withdrawal.objects.count(), 1)

    def test_direct_service_rejects_other_player_even_with_valid_actor(self):
        from .diamond_withdrawals import exchange_fish_for_diamonds
        from rest_framework.exceptions import PermissionDenied
        other = get_user_model().objects.create_user(username='other-player')
        player = Player.objects.create(user=other, name='other-player', player_type=self.kind)
        with self.assertRaises(PermissionDenied):
            exchange_fish_for_diamonds(actor=self.actor, player=player, amount='1', request_id=self.key)
        self.assertFalse(Withdrawal.objects.exists())

    def test_successful_replay_rechecks_permission_and_debt(self):
        self.assertEqual(self.post().status_code, 201)
        before = self.balances()
        Player.objects.filter(pk=self.player.pk).update(can_withdraw=False)
        self.assertEqual(self.post().status_code, 403)
        Player.objects.filter(pk=self.player.pk).update(can_withdraw=True)
        PlayerWallet.objects.filter(pk=self.wallet.pk).update(debt_balance=1)
        self.assertEqual(self.post().status_code, 400)
        self.assertEqual(before, self.balances())

    def assert_no_exchange(self, before):
        from .models import DiamondWithdrawalReceipt, WithdrawalAllocation
        self.assertEqual(before, self.balances())
        self.assertFalse(Withdrawal.objects.exists()); self.assertFalse(DiamondWithdrawalReceipt.objects.exists())
        self.assertFalse(WithdrawalAllocation.objects.exists()); self.assertFalse(ClientWalletLedger.objects.exists())
        self.assertFalse(WalletLedger.objects.filter(reference_type='withdrawal').exists())
        self.assertEqual((self.wallet.pending_balance,self.wallet.withdrawing_balance,self.wallet.debt_balance), (0,0,0))
        self.assertEqual((self.client_wallet.recharged_total,self.client_wallet.spent_total,self.earning.withdrawing_amount), (0,0,0))

    def test_final_receipt_failure_rolls_back_every_financial_write_and_key_can_retry(self):
        from unittest.mock import patch
        before = self.balances()
        with patch('apps.earnings.diamond_withdrawals.DiamondWithdrawalReceipt.objects.create', side_effect=RuntimeError('final receipt fail')):
            with self.assertRaisesRegex(RuntimeError, 'final receipt fail'): self.post()
        self.assert_no_exchange(before)
        self.assertEqual(self.post().status_code, 201)

    def test_client_ledger_failure_rolls_back_allocations_and_both_wallets(self):
        from unittest.mock import patch
        before = self.balances()
        with patch('apps.wallet.services.ClientWalletLedger.objects.create', side_effect=RuntimeError('ledger fail')):
            with self.assertRaisesRegex(RuntimeError, 'ledger fail'): self.post()
        self.assert_no_exchange(before)

    def test_second_fish_ledger_failure_rolls_back_first_ledger(self):
        from unittest.mock import patch
        from .wallet import write_ledger
        before = self.balances()
        count = [0]
        def fail_late(*args, **kwargs):
            count[0] += 1
            if count[0] == 2: raise RuntimeError('second ledger fail')
            return write_ledger(*args, **kwargs)
        with patch('apps.earnings.diamond_withdrawals.write_ledger', side_effect=fail_late):
            with self.assertRaisesRegex(RuntimeError, 'second ledger fail'): self.post()
        self.assert_no_exchange(before)

    def test_existing_paid_state_guards_block_all_manual_actions(self):
        from .withdrawals import approve_withdrawal, mark_withdrawal_paid, return_withdrawal
        from .payout_batches import approve_withdrawals_batch, mark_withdrawals_paid_batch
        from rest_framework.exceptions import ValidationError
        self.assertEqual(self.post().status_code, 201)
        row = Withdrawal.objects.get(); before = self.balances()
        for action in [lambda:approve_withdrawal(row), lambda:mark_withdrawal_paid(row),
            lambda:return_withdrawal(row, 'reject'), lambda:return_withdrawal(row, 'fail', failed=True),
            lambda:approve_withdrawals_batch([row.pk]), lambda:mark_withdrawals_paid_batch([row.pk])]:
            with self.subTest(action=action):
                with self.assertRaises(ValidationError): action()
        self.assertEqual(before, self.balances())
        self.assertEqual(Withdrawal.objects.get().get_status_display(), '已兑换')

    def test_list_preserves_original_cash_fields_and_adds_nullable_receipt_fields(self):
        from .models import EarningsConfig
        EarningsConfig.objects.update_or_create(key='default', defaults={'min_withdrawal_amount':Decimal('.1')})
        cash = self.api.post(URL, {'payment_method':'wechat', 'amount':'.1', 'account_name':'recipient',
            'account_no':'123456789', 'request_note':'legacy cash'}, format='json')
        self.assertEqual(cash.status_code, 201, cash.data)
        self.assertEqual((cash.json()['request_id'], cash.json()['diamond_amount']), (None, None))
        diamonds = self.post('1'); self.assertEqual(diamonds.status_code, 201)
        items = self.api.get(URL).json()['results']
        self.assertEqual(items, [diamonds.json(), cash.json()])
        self.assertEqual(cash.json()['account_no_masked'], '*****6789')

    def test_converted_balance_is_spendable_without_official_coin_or_recharge_source(self):
        from apps.wallet.coin_balance_service import pay_order_with_coin_aware_balance
        from apps.wallet.coin_sync import coin_backed_wallet_amount
        from apps.payments.models import Payment
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(coin_backed_wallet_amount(self.profile), 0)
        Order.objects.filter(pk=self.order.pk).update(status=Order.STATUS_PENDING_PAYMENT, paid=False)
        result = pay_order_with_coin_aware_balance(self.order.order_no, self.actor)
        self.assertEqual((result['status'], result['wechat_coin_units']), ('paid', 0))
        self.client_wallet.refresh_from_db(); self.assertEqual(self.client_wallet.balance, Decimal('.25'))
        self.assertEqual(self.client_wallet.recharged_total, 0)
        payment = Payment.objects.get(payment_no=result['payment_no'])
        self.assertEqual(payment.channel, 'balance')
        self.assertFalse(RechargeOrder.objects.exists())
        self.assertEqual(coin_backed_wallet_amount(self.profile), 0)

    def test_credit_preserves_unresolved_spend_reservation(self):
        from apps.wallet.spend_service import reserve, reserved
        ClientWallet.objects.filter(pk=self.client_wallet.pk).update(balance=Decimal('2'))
        attempt = reserve(self.profile, kind='gift', business_no='synthetic-reservation', key='reservation-key',
            amount=Decimal('1'), intent={'test':'no remote dispatch'})
        response = self.post('1'); self.assertEqual(response.status_code, 201, response.data)
        self.client_wallet.refresh_from_db(); attempt.refresh_from_db()
        self.assertEqual((self.client_wallet.balance, reserved(self.client_wallet), attempt.status), (Decimal('2.10'), Decimal('1'), 'prepared'))
