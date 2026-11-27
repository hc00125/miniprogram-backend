"""Real PostgreSQL wait graphs, bounded workers, no blind sleep races."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient
from .test_diamond_withdrawal import DiamondFixtures, URL
from .models import PlayerEarning, Withdrawal


@override_settings(ROOT_URLCONF='config.urls')
class DiamondConcurrencyTests(DiamondFixtures, TransactionTestCase):
    def limits(self):
        self.assertEqual(connection.vendor, 'postgresql')
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '8s'")
            cursor.execute("SET statement_timeout = '12s'")
            cursor.execute('SELECT pg_backend_pid()')
            return cursor.fetchone()[0]

    def worker(self, pids, name, ready, fn):
        connections.close_all()
        try:
            pids[name] = self.limits(); ready.set()
            return fn()
        finally:
            connections.close_all()

    def post_native(self, amount='12', key=None, method='diamonds'):
        api = APIClient(); api.force_authenticate(self.actor)
        data = dict(payment_method=method, amount=amount)
        if method == 'diamonds': data['request_id'] = self.key if key is None else key
        else: data.update(account_name='synthetic', account_no='offline')
        response = api.post(URL, data, format='json')
        return {'status':response.status_code, 'body':response.json()}

    def wait_for_lock(self, waiter, blocker):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute('SELECT wait_event_type, wait_event, pg_blocking_pids(pid) FROM pg_stat_activity WHERE pid=%s', [waiter])
                row = cursor.fetchone()
                if row and row[0] == 'Lock' and blocker in row[2]:
                    cursor.execute('SELECT pid,locktype,mode,granted,classid,objid,objsubid,relation::regclass::text FROM pg_locks WHERE pid IN (%s,%s) ORDER BY pid,locktype,mode', [waiter,blocker])
                    locks = [row for row in cursor.fetchall() if row[1] != 'relation' or row[-1] in {'auth_user','client_profiles','players','client_wallets','player_wallets','player_earnings','withdrawals','diamond_withdrawal_receipts'}]
                    self.assertTrue(any(lock[0] == waiter and not lock[3] for lock in locks))
                    print('DIAMOND_PG_LOCK', json.dumps({'test':self.id(), 'waiter':waiter,'blocker':blocker,'wait':row,'locks':locks},default=str))
                    return row
            time.sleep(.01)  # poll observed DB state, never a scheduling proof
        self.fail('No real ungranted PG lock for expected worker/blocker')

    def test_legacy_earning_lock_timeout_returns_retryable_conflict_and_rolls_back(self):
        pids = {}; ready = Event()
        before = self.balances()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                blocker = self.limits()
                PlayerEarning.objects.select_for_update().get(pk=self.earning.pk)
                future = pool.submit(self.worker, pids, 'exchange', ready, self.post_native)
                self.assertTrue(ready.wait(3))
                self.wait_for_lock(pids['exchange'], blocker)
                result = future.result(timeout=4)
                self.assertEqual(result['status'], 409, result)
                self.assertIn('原request_id', result['body']['detail'])
            self.assertEqual(before, self.balances())
            self.assertFalse(Withdrawal.objects.exists())
        self.assertEqual(self.post_native()['status'], 201)

    def compete_after_receipt(self, *, same_key=False, cash=False):
        import uuid
        from unittest.mock import patch
        from .models import DiamondWithdrawalReceipt
        from apps.wallet.models import ClientWalletLedger
        actual = DiamondWithdrawalReceipt.objects.create
        locked = Event(); release = Event(); ready1 = Event(); ready2 = Event(); pids = {}
        def gate(*args, **kwargs):
            row = actual(*args, **kwargs)
            locked.set()
            if not release.wait(5): raise AssertionError('receipt scheduling timeout')
            return row
        with patch('apps.earnings.diamond_withdrawals.DiamondWithdrawalReceipt.objects.create', side_effect=gate):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.worker, pids, 'first', ready1, self.post_native)
                try:
                    self.assertTrue(locked.wait(4))
                    second = pool.submit(self.worker, pids, 'second', ready2,
                        lambda:self.post_native(key=self.key if same_key else str(uuid.uuid4()), method='wechat' if cash else 'diamonds'))
                    self.assertTrue(ready2.wait(3))
                    self.wait_for_lock(pids['second'], pids['first'])
                finally: release.set()
                results = [first.result(timeout=10), second.result(timeout=10)]
        self.assertEqual([r['status'] for r in results], [201, 200 if same_key else 400], results)
        self.assertEqual(Withdrawal.objects.count(), 1)
        self.assertEqual(DiamondWithdrawalReceipt.objects.count(), 1)
        self.assertEqual(ClientWalletLedger.objects.filter(entry_type='fish_diamond_exchange').count(), 1)
        self.assertEqual(str(self.balances()[0]), '8.75')
        return results

    def test_same_key_concurrent_requests_claim_one_receipt(self):
        results = self.compete_after_receipt(same_key=True)
        self.assertEqual(results[0]['body'], results[1]['body'])

    def test_distinct_keys_cannot_double_spend(self):
        self.compete_after_receipt()

    def test_exchange_first_cash_competitor_cannot_double_spend(self):
        self.compete_after_receipt(cash=True)

    def test_cash_first_deferred_player_fk_does_not_deadlock_exchange_no_key_lock(self):
        from .withdrawals import create_withdrawal
        from .models import DiamondWithdrawalReceipt
        from decimal import Decimal
        locked=Event(); release=Event(); ready1=Event(); ready2=Event(); pids={}
        def cash():
            with transaction.atomic():
                row = create_withdrawal(self.player, Decimal('12'), 'wechat', 'synthetic', 'offline')
                locked.set()
                if not release.wait(5): raise AssertionError('cash scheduling timeout')
                # Real deferred FK into Player. FOR UPDATE in new service would
                # invert cash's wallet with Player; NO KEY UPDATE must allow it.
                with connection.cursor() as cursor: cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
            return row.withdrawal_no
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(self.worker,pids,'cash',ready1,cash)
            try:
                self.assertTrue(locked.wait(4))
                second=pool.submit(self.worker,pids,'exchange',ready2,self.post_native)
                self.assertTrue(ready2.wait(3))
                self.wait_for_lock(pids['exchange'],pids['cash'])
            finally: release.set()
            first.result(timeout=10)
            result=second.result(timeout=10)
        self.assertEqual(result['status'],400,result)
        self.assertEqual(Withdrawal.objects.count(),1)
        self.assertFalse(DiamondWithdrawalReceipt.objects.exists())
        self.assertEqual(str(self.balances()[0]),'8.75')
        self.wallet.refresh_from_db(); self.assertEqual(self.wallet.withdrawing_balance,12)

    def revoke_while_waiting(self, target):
        from .diamond_withdrawals import request_lock_id
        from apps.players.models import Player
        from django.contrib.auth import get_user_model
        pids={}; ready=Event(); before=self.balances()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                blocker=self.limits()
                with connection.cursor() as cursor: cursor.execute('SELECT pg_advisory_xact_lock(%s)',[request_lock_id(self.key)])
                future=pool.submit(self.worker,pids,'exchange',ready,self.post_native)
                self.assertTrue(ready.wait(3))
                row=self.wait_for_lock(pids['exchange'],blocker)
                self.assertEqual(row[1],'advisory')
                if target == 'permission': Player.objects.filter(pk=self.player.pk).update(can_withdraw=False)
                elif target == 'user': get_user_model().objects.filter(pk=self.actor.pk).update(is_active=False)
            result=future.result(timeout=10)
        self.assertEqual(result['status'],403,result)
        self.assertEqual(before,self.balances()); self.assertFalse(Withdrawal.objects.exists())

    def test_permission_revoked_during_uuid_wait_is_rechecked(self):
        self.revoke_while_waiting('permission')

    def test_user_disabled_during_uuid_wait_is_rechecked(self):
        self.revoke_while_waiting('user')

    def test_successful_replay_revoked_during_uuid_wait_is_rechecked(self):
        from .diamond_withdrawals import request_lock_id
        from apps.players.models import Player
        self.assertEqual(self.post_native()['status'],201)
        pids={}; ready=Event(); before=self.balances()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                blocker=self.limits()
                with connection.cursor() as cursor: cursor.execute('SELECT pg_advisory_xact_lock(%s)',[request_lock_id(self.key)])
                future=pool.submit(self.worker,pids,'exchange',ready,self.post_native)
                self.assertTrue(ready.wait(3)); self.wait_for_lock(pids['exchange'],blocker)
                Player.objects.filter(pk=self.player.pk).update(can_withdraw=False)
            result=future.result(timeout=10)
        self.assertEqual(result['status'],403,result)
        self.assertEqual(before,self.balances()); self.assertEqual(Withdrawal.objects.count(),1)

    def test_player_permission_revoked_while_waiting_on_real_player_row(self):
        from apps.players.models import Player
        pids={}; ready=Event(); before=self.balances()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                blocker=self.limits()
                Player.objects.select_for_update(no_key=True).get(pk=self.player.pk)
                future=pool.submit(self.worker,pids,'exchange',ready,self.post_native)
                self.assertTrue(ready.wait(3)); self.wait_for_lock(pids['exchange'],blocker)
                Player.objects.filter(pk=self.player.pk).update(can_withdraw=False)
            result=future.result(timeout=10)
        self.assertEqual(result['status'],403,result)
        self.assertEqual(before,self.balances()); self.assertFalse(Withdrawal.objects.exists())

    def real_admin_ban(self, admin_actor):
        from types import SimpleNamespace
        from django.contrib import admin
        from apps.accounts.admin import ClientProfileAdmin
        from apps.accounts.models import ClientProfile
        obj=ClientProfile.objects.get(pk=self.profile.pk)
        obj.account_status='banned'; obj.account_suspended_until=None; obj.account_restriction_reason='synthetic real admin test'
        ClientProfileAdmin(ClientProfile,admin.site).save_model(SimpleNamespace(user=admin_actor),obj,SimpleNamespace(),True)

    def test_real_profile_admin_first_ban_blocks_waiter_and_profile_lock_is_no_key(self):
        from django.contrib.auth import get_user_model
        from apps.players.models import Player
        Player.objects.filter(pk=self.player.pk).update(is_online=True)
        admin_actor=get_user_model().objects.create_superuser('diamond-lock-admin',password='synthetic-unused')
        pids={}; ready=Event(); before=self.balances()
        with ThreadPoolExecutor(max_workers=2) as pool:
            with transaction.atomic():
                blocker=self.limits(); self.real_admin_ban(admin_actor)
                def key_share():
                    with transaction.atomic():
                        with connection.cursor() as cursor:
                            cursor.execute('SELECT id FROM client_profiles WHERE id=%s FOR KEY SHARE',[self.profile.pk])
                            return cursor.fetchone()[0]
                # Actual admin UPDATE must be NO KEY UPDATE compatible, not a
                # made-up SELECT FOR UPDATE writer which would block FK checks.
                key_ready=Event()
                fk=pool.submit(self.worker,pids,'fk',key_ready,key_share)
                self.assertEqual(fk.result(timeout=2),self.profile.pk)
                future=pool.submit(self.worker,pids,'exchange',ready,self.post_native)
                self.assertTrue(ready.wait(3)); row=self.wait_for_lock(pids['exchange'],blocker)
                self.assertEqual(row[1],'advisory')
            result=future.result(timeout=10)
        self.assertEqual(result['status'],423,result)
        self.assertEqual(before,self.balances()); self.assertFalse(Withdrawal.objects.exists())
        self.player.refresh_from_db(); self.assertFalse(self.player.is_online)

    def test_exchange_first_real_profile_admin_waits_and_then_bans_without_refunding_exchange(self):
        from django.contrib.auth import get_user_model
        from .models import DiamondWithdrawalReceipt
        from unittest.mock import patch
        admin_actor=get_user_model().objects.create_superuser('diamond-lock-admin',password='synthetic-unused')
        actual=DiamondWithdrawalReceipt.objects.create
        locked=Event(); release=Event(); ready1=Event(); ready2=Event(); pids={}
        def gate(*args,**kwargs):
            row=actual(*args,**kwargs); locked.set()
            if not release.wait(5): raise AssertionError('exchange admin scheduling timeout')
            return row
        def ban():
            with transaction.atomic(): self.real_admin_ban(admin_actor)
            return True
        with patch('apps.earnings.diamond_withdrawals.DiamondWithdrawalReceipt.objects.create',side_effect=gate):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first=pool.submit(self.worker,pids,'exchange',ready1,self.post_native)
                try:
                    self.assertTrue(locked.wait(4))
                    writer=pool.submit(self.worker,pids,'admin',ready2,ban)
                    self.assertTrue(ready2.wait(3)); self.wait_for_lock(pids['admin'],pids['exchange'])
                finally: release.set()
                self.assertEqual(first.result(timeout=10)['status'],201)
                self.assertTrue(writer.result(timeout=10))
        self.assertEqual(str(self.balances()[0]),'8.75')
        self.profile.refresh_from_db(); self.assertEqual(self.profile.account_status,'banned')
        self.assertEqual(DiamondWithdrawalReceipt.objects.count(),1)

    def test_real_commit_response_loss_recovery_on_new_connection_never_repeats_transfer(self):
        from unittest.mock import patch
        from .models import DiamondWithdrawalReceipt, WalletLedger
        from apps.wallet.models import ClientWalletLedger
        api=APIClient(); api.force_authenticate(self.actor); api.raise_request_exception=False
        with patch('apps.earnings.views.WithdrawalSerializer',side_effect=ConnectionError('synthetic response lost AFTER service commit')):
            lost=api.post(URL,dict(payment_method='diamonds',amount='12',request_id=self.key),format='json')
        self.assertEqual(lost.status_code,500)
        self.assertFalse(connection.in_atomic_block)
        before=self.balances()
        connections.close_all()
        recovered=api.get(URL+'/diamond/'+self.key)
        self.assertEqual(recovered.status_code,200,recovered.content)
        replay=api.post(URL,dict(payment_method='diamonds',amount='12',request_id=self.key),format='json')
        self.assertEqual(replay.status_code,200,replay.content)
        self.assertEqual(recovered.json(),replay.json())
        self.assertEqual(before,self.balances())
        self.assertEqual(DiamondWithdrawalReceipt.objects.count(),1)
        self.assertEqual(ClientWalletLedger.objects.filter(entry_type='fish_diamond_exchange').count(),1)
        self.assertEqual(WalletLedger.objects.filter(reference_type='withdrawal').count(),2)

    def release_competition(self, release_first):
        from unittest.mock import patch
        from . import settlements, diamond_withdrawals
        from .models import PlayerWallet, DiamondWithdrawalReceipt
        from decimal import Decimal
        PlayerEarning.objects.filter(pk=self.earning.pk).update(status='pending',available_amount=0)
        PlayerWallet.objects.filter(pk=self.wallet.pk).update(pending_balance=Decimal('20.75'))
        locked=Event(); release=Event(); ready1=Event(); ready2=Event(); pids={}
        actual_release=settlements._release_earning_locked
        actual_number=diamond_withdrawals.generate_withdrawal_no
        def gate_release(*args,**kwargs):
            locked.set()
            if not release.wait(5): raise AssertionError('release scheduling timeout')
            return actual_release(*args,**kwargs)
        def gate_exchange():
            locked.set()
            if not release.wait(5): raise AssertionError('exchange release scheduling timeout')
            return actual_number()
        def real_release():
            return settlements.release_due_earnings(player=self.player)
        target='apps.earnings.settlements._release_earning_locked' if release_first else 'apps.earnings.diamond_withdrawals.generate_withdrawal_no'
        with patch(target,side_effect=gate_release if release_first else gate_exchange):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first=pool.submit(self.worker,pids,'first',ready1,real_release if release_first else self.post_native)
                try:
                    self.assertTrue(locked.wait(4))
                    second=pool.submit(self.worker,pids,'second',ready2,self.post_native if release_first else real_release)
                    self.assertTrue(ready2.wait(3)); self.wait_for_lock(pids['second'],pids['first'])
                finally: release.set()
                results=[first.result(timeout=10),second.result(timeout=10)]
        exchange=results[1] if release_first else results[0]
        self.assertEqual(exchange['status'],201,results)
        self.assertEqual(results[0] if release_first else results[1],1)
        self.wallet.refresh_from_db(); self.earning.refresh_from_db()
        self.assertEqual((self.wallet.available_balance,self.wallet.pending_balance,self.wallet.withdrawn_total),
            (Decimal('29.50'),Decimal(0),Decimal(12)))
        self.assertEqual(self.earning.withdrawn_amount,Decimal(12) if release_first else Decimal(0))
        self.assertEqual(DiamondWithdrawalReceipt.objects.count(),1)

    def test_real_wage_release_first_serializes_with_conversion(self):
        self.release_competition(True)

    def test_conversion_first_real_wage_release_waits_without_deadlock(self):
        self.release_competition(False)
