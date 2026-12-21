import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from queue import Queue
from threading import Barrier
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, connections, transaction
from django.test import Client, TransactionTestCase
from apps.accounts.models import ClientProfile
from apps.earnings.models import PlayerWallet, WalletAdjustment, WalletLedger
from apps.orders.models import Order
from apps.staff_console.models import Operation, OperationEvidence, StaffAccount
from apps.staff_finance.models import ReceiptClaim
from apps.wallet.models import ClientWallet, ClientWalletLedger
from .test_finance import FinanceFixture, BOSS_URL, FINE_URL, PERMISSIONS


class FinanceConcurrencyTests(FinanceFixture, TransactionTestCase):
    def worker(self, url, payload, actor_id, barrier=None, pid_queue=None):
        close_old_connections()
        try:
            actor = get_user_model().objects.get(pk=actor_id)
            client = Client()
            client.cookies['sessionid'] = self.session_keys[actor_id]
            if pid_queue is not None:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pid_queue.put(cursor.fetchone()[0])
            if barrier is not None:
                barrier.wait(timeout=10)
            response = self.post(url, payload, client, actor)
            return response.status_code, response.json()
        finally:
            connections.close_all()

    def race(self, url, payloads, actor_ids):
        self.session_keys = {}
        for actor_id in set(actor_ids):
            client = Client(); client.force_login(get_user_model().objects.get(pk=actor_id))
            self.session_keys[actor_id] = client.cookies['sessionid'].value
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.worker, url, p, a, barrier) for p, a in zip(payloads, actor_ids)]
            return [future.result(timeout=20) for future in futures]

    def fine_payload(self):
        return {'operation_id': str(uuid.uuid4()), 'player_id': self.player.pk, 'fish_amount': '7.25', 'reason': '合成并发罚款'}

    def test_same_uuid_concurrent_credit_runs_once_and_replays(self):
        payload = self.boss_payload()
        results = self.race(BOSS_URL, [payload, payload], [self.actor.pk, self.actor.pk])
        self.assertEqual([r[0] for r in results], [200, 200])
        self.assertEqual(sorted(r[1]['data']['replayed'] for r in results), [False, True])
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('11.23'))
        self.assertEqual((Operation.objects.count(), ReceiptClaim.objects.count(), ClientWalletLedger.objects.count()), (1, 1, 1))

    def test_same_receipt_different_uuid_same_actor_credit_once(self):
        payload = self.boss_payload()
        results = self.race(BOSS_URL, [payload, dict(payload, operation_id=str(uuid.uuid4()))], [self.actor.pk, self.actor.pk])
        self.assertEqual(sorted(r[0] for r in results), [200, 409])
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('11.23'))
        self.assertEqual((Operation.objects.count(), ReceiptClaim.objects.count(), ClientWalletLedger.objects.count()), (1, 1, 1))

    def test_same_receipt_different_uuid_actor_and_boss_rolls_back_loser_everywhere(self):
        from apps.staff_finance import views
        actor = get_user_model().objects.create_user(username='concurrent-other-actor')
        StaffAccount.objects.create(user=actor, display_name='合成另一客服', permissions=PERMISSIONS)
        boss = get_user_model().objects.create_user(username='concurrent-other-boss')
        profile = ClientProfile.objects.create(user=boss, nickname='合成另一老板', openid='concurrent-openid')
        wallet, _ = ClientWallet.objects.get_or_create(profile=profile)
        wallet.balance = Decimal('10.00'); wallet.save(update_fields=['balance'])
        order = Order.objects.create(order_no='SYNTHETICORDER002', boss_user=boss, boss_wechat='synthetic', package=self.package, required_players=1)
        client = Client(); client.force_login(actor)
        first = self.boss_payload()
        second = dict(first, operation_id=str(uuid.uuid4()), boss_profile_id=profile.pk, order_no=order.order_no, evidence_ids=[self.screenshot(client=client, actor=actor)])
        barrier = Barrier(2)
        real_service = views.create_manual_wallet_adjustment
        def synchronize_real_service(**kwargs):
            barrier.wait(timeout=10)
            return real_service(**kwargs)
        with patch.object(views, 'create_manual_wallet_adjustment', synchronize_real_service):
            results = self.race(BOSS_URL, [first, second], [self.actor.pk, actor.pk])
        self.assertEqual(sorted(r[0] for r in results), [200, 409], results)
        self.wallet.refresh_from_db(); wallet.refresh_from_db()
        self.assertEqual(sorted([self.wallet.balance, wallet.balance]), [Decimal('10.00'), Decimal('11.23')])
        self.assertEqual((Operation.objects.count(), ReceiptClaim.objects.count(), ClientWalletLedger.objects.count()), (1, 1, 1))
        self.assertEqual(OperationEvidence.objects.count(), 1)
        loser = next(p for p, result in zip([first, second], results) if result[0] == 409)
        self.assertFalse(Operation.objects.filter(pk=loser['operation_id']).exists())

    def test_same_uuid_different_actor_conflicts_without_leaking_other_receipt(self):
        actor = get_user_model().objects.create_user(username='concurrent-uuid-actor')
        StaffAccount.objects.create(user=actor, display_name='合成另一客服', permissions=PERMISSIONS)
        client = Client(); client.force_login(actor)
        first = self.boss_payload()
        second = dict(first, evidence_ids=[self.screenshot(client=client, actor=actor)])
        results = self.race(BOSS_URL, [first, second], [self.actor.pk, actor.pk])
        self.assertEqual(sorted(r[0] for r in results), [200, 409])
        self.assertEqual((Operation.objects.count(), ReceiptClaim.objects.count(), ClientWalletLedger.objects.count()), (1, 1, 1))

    def test_same_uuid_concurrent_fine_runs_once(self):
        PlayerWallet.objects.create(player=self.player, available_balance=Decimal('3.00'))
        payload = self.fine_payload()
        results = self.race(FINE_URL, [payload, payload], [self.actor.pk, self.actor.pk])
        self.assertEqual([r[0] for r in results], [200, 200], results)
        self.assertEqual(sorted(r[1]['data']['replayed'] for r in results), [False, True])
        wallet = PlayerWallet.objects.get(player=self.player)
        self.assertEqual((wallet.available_balance, wallet.debt_balance), (Decimal('0.00'), Decimal('4.25')))
        self.assertEqual((Operation.objects.count(), WalletAdjustment.objects.count(), WalletLedger.objects.count()), (1, 1, 2))

    def test_distinct_uuid_concurrent_fines_have_real_sequential_bucket_snapshots(self):
        PlayerWallet.objects.create(player=self.player, available_balance=Decimal('10.00'), pending_balance=Decimal('8.00'))
        results = self.race(FINE_URL, [self.fine_payload(), self.fine_payload()], [self.actor.pk, self.actor.pk])
        self.assertEqual([r[0] for r in results], [200, 200], results)
        wallet = PlayerWallet.objects.get(player=self.player)
        self.assertEqual((wallet.available_balance, wallet.debt_balance, wallet.pending_balance), (Decimal('0.00'), Decimal('4.50'), Decimal('8.00')))
        snapshots = sorted([r[1]['data']['before']['available_balance'] for r in results])
        self.assertEqual(snapshots, ['10.00', '2.75'])
        self.assertEqual(WalletAdjustment.objects.count(), 2)

    def wait_for_blocked_pid(self, pid):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute('SELECT EXISTS(SELECT 1 FROM pg_locks WHERE pid=%s AND NOT granted)', [pid])
                if cursor.fetchone()[0]:
                    return
            time.sleep(0.02)
        self.fail('Expected request to wait on a real PostgreSQL lock')

    def revoke_while_waiting(self, url, payload, permission, lock_kind, disabled=False):
        admin = get_user_model().objects.create_superuser(username='synthetic-revocation-admin', password='synthetic-admin-only')
        client = Client(); client.force_login(admin)
        self.session_keys = {self.actor.pk: self.client.cookies['sessionid'].value}
        queue = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                if lock_kind == 'uuid':
                    key = int.from_bytes(uuid.UUID(payload['operation_id']).bytes[:8], 'big', signed=True)
                    with connection.cursor() as cursor:
                        cursor.execute('SELECT pg_advisory_xact_lock(%s)', [key])
                else:
                    get_user_model().objects.select_for_update().get(pk=self.actor.pk)
                future = pool.submit(self.worker, url, payload, self.actor.pk, pid_queue=queue)
                self.wait_for_blocked_pid(queue.get(timeout=10))
                kind = 'status' if disabled else 'permissions'
                fields = {'enabled': False} if disabled else {'permissions': [p for p in PERMISSIONS if p != permission]}
                response = self.post('/staff/api/accounts/%s/%s/' % (self.actor.pk, kind), dict(fields, operation_id=str(uuid.uuid4())), client, admin)
                self.assertEqual(response.status_code, 200, response.content)
            result = future.result(timeout=20)
        self.assertEqual(result[0], 403, result)
        self.assertFalse(Operation.objects.filter(pk=payload['operation_id']).exists())
        self.assertEqual(ReceiptClaim.objects.count(), 0)
        self.assertEqual(ClientWalletLedger.objects.count(), 0)
        self.assertEqual(WalletAdjustment.objects.count(), 0)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('10.00'))

    def test_credit_permission_revoked_while_waiting_uuid_lock(self):
        self.revoke_while_waiting(BOSS_URL, self.boss_payload(), 'staff_console.credit_boss', 'uuid')

    def test_debit_permission_revoked_while_waiting_actor_lock(self):
        self.revoke_while_waiting(BOSS_URL, self.boss_payload(direction='debit', evidence_ids=[self.screenshot('debit_boss')]), 'staff_console.debit_boss', 'actor')

    def test_fine_permission_revoked_while_waiting_uuid_lock(self):
        self.revoke_while_waiting(FINE_URL, self.fine_payload(), 'staff_console.fine_player', 'uuid')

    def test_staff_disabled_while_waiting_actor_lock(self):
        self.revoke_while_waiting(BOSS_URL, self.boss_payload(), 'staff_console.credit_boss', 'actor', disabled=True)

    def test_same_receipt_different_actor_same_boss_credit_once(self):
        other = get_user_model().objects.create_user(username='same-boss-other-actor')
        StaffAccount.objects.create(user=other, display_name='合成另客服', permissions=PERMISSIONS)
        client = Client(); client.force_login(other)
        payload = self.boss_payload()
        second = dict(payload, operation_id=str(uuid.uuid4()), evidence_ids=[self.screenshot(client=client, actor=other)])
        results = self.race(BOSS_URL, [payload, second], [self.actor.pk, other.pk])
        self.assertEqual(sorted(r[0] for r in results), [200, 409], results)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('11.23'))
        self.assertEqual((Operation.objects.count(), ReceiptClaim.objects.count(), ClientWalletLedger.objects.count()), (1, 1, 1))

    def test_same_receipt_concurrent_debit_never_double_debits(self):
        payload = self.boss_payload(direction='debit', evidence_ids=[self.screenshot('debit_boss')])
        results = self.race(BOSS_URL, [payload, dict(payload, operation_id=str(uuid.uuid4()))], [self.actor.pk, self.actor.pk])
        self.assertEqual(sorted(r[0] for r in results), [200, 409])
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal('8.77'))
        self.assertEqual(ClientWalletLedger.objects.count(), 1)

    def test_same_uuid_changed_amount_concurrent_conflicts(self):
        payload = self.boss_payload()
        results = self.race(BOSS_URL, [payload, dict(payload, diamonds='12.4')], [self.actor.pk, self.actor.pk])
        self.assertEqual(sorted(r[0] for r in results), [200, 409])
        self.wallet.refresh_from_db()
        self.assertIn(self.wallet.balance, [Decimal('11.23'), Decimal('11.24')])
        self.assertEqual(ClientWalletLedger.objects.count(), 1)

    def test_same_uuid_changed_fine_concurrent_conflicts(self):
        payload = self.fine_payload()
        results = self.race(FINE_URL, [payload, dict(payload, fish_amount='7.26')], [self.actor.pk, self.actor.pk])
        self.assertEqual(sorted(r[0] for r in results), [200, 409])
        self.assertEqual(WalletAdjustment.objects.count(), 1)
