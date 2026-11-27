import uuid
from decimal import Decimal
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from apps.earnings.models import PlayerWallet, WalletAdjustment, WalletLedger
from apps.staff_console.models import Operation, StaffAccount
from apps.staff_finance.models import ReceiptClaim
from apps.wallet.models import ClientWalletLedger
from .test_finance import FinanceFixture, BOSS_URL, FINE_URL, PERMISSIONS


class SecurityTests(FinanceFixture, TestCase):
    def fine_payload(self, **changes):
        payload = {'operation_id': str(uuid.uuid4()), 'player_id': self.player.pk, 'fish_amount': '7.25', 'reason': '合成罚款'}
        payload.update(changes)
        return payload

    def test_anonymous_ordinary_disabled_and_revoked_rejected(self):
        boss = self.boss_payload()
        fine = self.fine_payload()
        for url, payload in [(BOSS_URL, boss), (FINE_URL, fine)]:
            self.assertEqual(self.post(url, payload, Client()).status_code, 401)
        ordinary = Client(); ordinary.force_login(self.boss)
        for url, payload in [(BOSS_URL, boss), (FINE_URL, fine)]:
            self.assertEqual(self.post(url, payload, ordinary, self.boss).status_code, 403)
        for enabled, permissions in [(False, PERMISSIONS), (True, ['staff_console.access_console'])]:
            self.account.enabled = enabled; self.account.permissions = permissions; self.account.save()
            for url, payload in [(BOSS_URL, boss), (FINE_URL, fine)]:
                self.assertEqual(self.post(url, payload).status_code, 403)
        self.assertEqual(Operation.objects.count(), 0)

    def test_csrf_required_for_both_financial_posts(self):
        client = Client(enforce_csrf_checks=True); client.force_login(self.actor)
        for url, payload in [(BOSS_URL, self.boss_payload()), (FINE_URL, self.fine_payload())]:
            self.assertEqual(self.post(url, payload, client).status_code, 403)
        # The real session and CSRF cookie flow, not a csrf_exempt bypass.
        client.get('/staff/')
        token = client.cookies['csrftoken'].value
        response = client.post(FINE_URL, self.fine_payload(), content_type='application/json', HTTP_X_STAFF_ACTOR=str(self.actor.pk), HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200, response.content)

    def test_wrong_direction_and_cross_actor_private_evidence_rejected(self):
        payload = self.boss_payload(evidence_ids=[self.screenshot('debit_boss')])
        self.assertEqual(self.post(BOSS_URL, payload).status_code, 403)
        other = get_user_model().objects.create_user(username='other-evidence-owner')
        StaffAccount.objects.create(user=other, display_name='合成其他客服', permissions=PERMISSIONS)
        client = Client(); client.force_login(other)
        foreign = self.screenshot(client=client, actor=other)
        self.assertEqual(self.post(BOSS_URL, self.boss_payload(evidence_ids=[foreign])).status_code, 403)
        self.assertEqual(self.post(FINE_URL, self.fine_payload(evidence_ids=[self.screenshot()])).status_code, 403)
        self.assertEqual(Operation.objects.count(), 0)

    def test_evidence_cannot_be_reused_after_purpose_revocation(self):
        payload = self.boss_payload()
        file_url = '/staff/api/evidence/' + payload['evidence_ids'][0] + '/file/'
        self.account.permissions = ['staff_console.access_console', 'staff_console.debit_boss']; self.account.save()
        self.assertEqual(self.client.get(file_url).status_code, 404)
        self.assertEqual(self.post(BOSS_URL, payload).status_code, 403)
        self.assertEqual(ClientWalletLedger.objects.count(), 0)

    def test_fine_replay_changed_payload_cross_actor_and_recovery(self):
        payload = self.fine_payload()
        response = self.post(FINE_URL, payload)
        self.assertEqual(response.status_code, 200, response.content)
        original = response.json()['data']
        replay = self.post(FINE_URL, payload).json()['data']
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['adjustment_id'], original['adjustment_id'])
        self.assertEqual(self.post(FINE_URL, dict(payload, fish_amount='7.26')).status_code, 409)
        other = get_user_model().objects.create_user(username='other-fine-actor')
        StaffAccount.objects.create(user=other, display_name='合成其它', permissions=PERMISSIONS)
        client = Client(); client.force_login(other)
        self.assertEqual(self.post(FINE_URL, payload, client, other).status_code, 409)
        self.assertEqual(client.get('/staff/api/operations/' + payload['operation_id'] + '/').status_code, 404)
        restore = self.client.get('/staff/api/operations/' + payload['operation_id'] + '/').json()['data']
        self.assertEqual(restore['status'], 'succeeded')
        self.assertEqual(restore['result']['adjustment_id'], original['adjustment_id'])
        self.assertEqual(WalletAdjustment.objects.count(), 1)

    def test_excess_debit_rolls_back_operation_and_receipt(self):
        payload = self.boss_payload(direction='debit', diamonds='100.1', evidence_ids=[self.screenshot('debit_boss')])
        self.assertEqual(self.post(BOSS_URL, payload).status_code, 400)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('10.00'))
        self.assertEqual(Operation.objects.count(), 0)
        self.assertEqual(ReceiptClaim.objects.count(), 0)
        self.assertEqual(ClientWalletLedger.objects.count(), 0)

    def test_final_audit_save_failure_rolls_back_boss_money_index_and_evidence(self):
        payload = self.boss_payload()
        real_save = Operation.save
        def fail_final(instance, *args, **kwargs):
            if instance.status == 'succeeded':
                raise RuntimeError('synthetic audit failure')
            return real_save(instance, *args, **kwargs)
        with patch.object(Operation, 'save', fail_final):
            response = self.post(BOSS_URL, payload)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()['error']['code'], 'operation_failed')
        self.assertEqual(self.client.get('/staff/api/operations/' + payload['operation_id'] + '/').status_code, 404)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('10.00'))
        self.assertEqual(ClientWalletLedger.objects.count(), 0)
        self.assertEqual(ReceiptClaim.objects.count(), 0)
        self.assertEqual(Operation.objects.count(), 0)
        self.assertEqual(self.post(BOSS_URL, payload).status_code, 200)

    def test_final_audit_save_failure_rolls_back_fine_all_buckets_and_ledgers(self):
        wallet = PlayerWallet.objects.create(player=self.player, pending_balance=Decimal('9.00'), available_balance=Decimal('3.00'))
        payload = self.fine_payload()
        real_save = Operation.save
        def fail_final(instance, *args, **kwargs):
            if instance.status == 'succeeded':
                raise RuntimeError('synthetic audit failure')
            return real_save(instance, *args, **kwargs)
        with patch.object(Operation, 'save', fail_final):
            self.assertEqual(self.post(FINE_URL, payload).status_code, 500)
        wallet.refresh_from_db()
        self.assertEqual((wallet.pending_balance, wallet.available_balance, wallet.debt_balance), (Decimal('9.00'), Decimal('3.00'), Decimal('0.00')))
        self.assertEqual(WalletAdjustment.objects.count(), 0)
        self.assertEqual(WalletLedger.objects.count(), 0)
        self.assertEqual(Operation.objects.count(), 0)
        self.assertEqual(self.post(FINE_URL, payload).status_code, 200)

    def test_real_money_service_later_ledger_failure_rolls_back_first_bucket(self):
        wallet = PlayerWallet.objects.create(player=self.player, available_balance=Decimal('3.00'))
        real_save = WalletLedger.save
        def fail_debt(instance, *args, **kwargs):
            if instance.bucket == 'debt':
                raise RuntimeError('synthetic second ledger failure')
            return real_save(instance, *args, **kwargs)
        with patch.object(WalletLedger, 'save', fail_debt):
            self.assertEqual(self.post(FINE_URL, self.fine_payload()).status_code, 500)
        wallet.refresh_from_db()
        self.assertEqual(wallet.available_balance, Decimal('3.00'))
        self.assertEqual(wallet.debt_balance, Decimal('0.00'))
        self.assertEqual(WalletLedger.objects.count(), 0)
        self.assertEqual(WalletAdjustment.objects.count(), 0)
        self.assertEqual(Operation.objects.count(), 0)

    def test_query_permissions_methods_empty_and_bad_page(self):
        for url in ['/staff/api/finance/bosses/', '/staff/api/finance/players/']:
            self.assertEqual(Client().get(url).status_code, 401)
            self.assertEqual(self.client.post(url, {}, HTTP_X_STAFF_ACTOR=str(self.actor.pk)).status_code, 405)
            self.assertEqual(self.client.get(url + '?q=nomatch').json()['data'], {'results': [], 'page': 1, 'pages': 1, 'count': 0})
            for page in ['0', '-1', 'abc', '2']:
                self.assertEqual(self.client.get(url + '?page=' + page).status_code, 400)
        self.account.permissions = ['staff_console.access_console']; self.account.save()
        self.assertEqual(self.client.get('/staff/api/finance/bosses/').status_code, 403)
        self.assertEqual(self.client.get('/staff/api/finance/players/').status_code, 403)
        self.account.permissions = ['staff_console.access_console', 'staff_console.debit_boss']; self.account.save()
        self.assertEqual(self.client.get('/staff/api/finance/bosses/').status_code, 200)

    def test_missing_required_post_fields_are_explicit_400(self):
        payload = self.boss_payload()
        for field in payload:
            with self.subTest(field=field):
                invalid = dict(payload); invalid.pop(field)
                self.assertEqual(self.post(BOSS_URL, invalid).status_code, 400)
        payload = self.fine_payload()
        for field in ['operation_id', 'player_id', 'fish_amount', 'reason']:
            with self.subTest(field=field):
                invalid = dict(payload); invalid.pop(field)
                self.assertEqual(self.post(FINE_URL, invalid).status_code, 400)
        self.assertEqual(Operation.objects.count(), 0)

    def test_smallest_diamond_and_integer_are_exact_and_no_fake_cash_totals(self):
        for amount, expected in [('0.1', Decimal('0.01')), ('1', Decimal('0.10'))]:
            payload = self.boss_payload(diamonds=amount, external_receipt_no='SYNTHETIC-' + amount)
            response = self.post(BOSS_URL, payload)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(ClientWalletLedger.objects.get(pk=response.json()['data']['ledger_id']).amount, expected)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.recharged_total, Decimal('0.00'))
        self.assertEqual(self.wallet.spent_total, Decimal('0.00'))

    def test_fine_exact_smallest_fish_and_available_only(self):
        wallet = PlayerWallet.objects.create(player=self.player, pending_balance=Decimal('5.00'), available_balance=Decimal('1.00'))
        response = self.post(FINE_URL, self.fine_payload(fish_amount='0.01'))
        self.assertEqual(response.status_code, 200)
        wallet.refresh_from_db()
        self.assertEqual(wallet.available_balance, Decimal('0.99'))
        self.assertEqual(wallet.pending_balance, Decimal('5.00'))
        self.assertEqual(wallet.debt_balance, Decimal('0.00'))
        entries = WalletLedger.objects.filter(pk__in=response.json()['data']['ledger_ids'])
        self.assertEqual(entries.count(), 1)
        self.assertEqual(entries.get().delta, Decimal('-0.01'))

    def test_lost_success_response_recovers_original_operation_without_money_retry(self):
        payload = self.boss_payload()
        self.post(BOSS_URL, payload)  # Simulate discarding the successful HTTP response.
        restore = self.client.get('/staff/api/operations/' + payload['operation_id'] + '/')
        self.assertEqual(restore.status_code, 200)
        data = restore.json()['data']
        self.assertEqual(data['operation_id'], payload['operation_id'])
        self.assertEqual(data['actor_id'], self.actor.pk)
        self.assertEqual(data['status'], 'succeeded')
        self.assertEqual(data['result']['balance_after_diamonds'], '112.3')
        self.assertEqual(ClientWalletLedger.objects.count(), 1)

    def test_index_failure_rolls_back_actual_manual_ledger_and_wallet(self):
        payload = self.boss_payload()
        with patch.object(ReceiptClaim, 'save', side_effect=RuntimeError('synthetic index failure')):
            response = self.post(BOSS_URL, payload)
        self.assertEqual(response.status_code, 500)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('10.00'))
        self.assertEqual(Operation.objects.count(), 0)
        self.assertEqual(ReceiptClaim.objects.count(), 0)
        self.assertEqual(ClientWalletLedger.objects.count(), 0)
        self.assertEqual(self.post(BOSS_URL, payload).status_code, 200)
