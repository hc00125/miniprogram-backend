"""Real PG/Admin/audit lock-order regressions; SQL is never replaced."""
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from apps.accounts.admin import ClientProfileAdmin
from apps.accounts.models import ClientProfile, AccountRestrictionLog
from apps.staff_console.tests import test_qa_acceptance as fixtures
from apps.staff_console.models import Operation, StaffAccount
from .models import OrderPlayer
from .staff_roster_models import StaffRosterChange, StaffServiceSegment


@override_settings(ROOT_URLCONF='config.urls', KOOK_ENABLED=False)
class StaffRosterAdminLockTests(TransactionTestCase):
    setUp = fixtures.QAIndependentAcceptance.setUp
    player = fixtures.QAIndependentAcceptance.player

    def limits(self):
        self.assertEqual(connection.vendor, 'postgresql')
        self.assertTrue(apps.is_installed('apps.gifts'))
        with connection.cursor() as cursor:
            cursor.execute('SET lock_timeout TO %s', ['8s'])
            cursor.execute('SET statement_timeout TO %s', ['12s'])
            cursor.execute('SELECT pg_backend_pid()')
            return cursor.fetchone()[0]

    def wait_for_lock(self, waiter, blocker):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute('SELECT wait_event_type, wait_event, pg_blocking_pids(pid) FROM pg_stat_activity WHERE pid=%s', [waiter])
                row = cursor.fetchone()
                if row and row[0] == 'Lock' and blocker in row[2]:
                    cursor.execute('SELECT pid,locktype,mode,granted,classid,objid,objsubid,relation::regclass::text FROM pg_locks WHERE pid IN (%s,%s) ORDER BY pid,locktype,mode', [waiter, blocker])
                    locks = [lock for lock in cursor.fetchall() if lock[1] != 'relation' or lock[-1] in ('auth_user', 'client_profiles', 'players', 'orders', 'staff_console_staffaccount')]
                    print('FIX2 real PG lock graph:', json.dumps({'test':self.id(), 'waiter':waiter, 'blocker':blocker, 'wait':row, 'locks':locks}, default=str))
                    return row
            time.sleep(.01)
        self.fail('Expected real PostgreSQL wait with the exact blocker')

    def expired_profile(self):
        return ClientProfile.objects.create(user=self.incoming.user, nickname='expired-lock-account', openid='fix2-expired',
            account_status=ClientProfile.ACCOUNT_STATUS_SUSPENDED, account_suspended_until=timezone.now()-timedelta(seconds=1))

    def replace_http(self):
        response = self.c.post('/staff/api/operations/orders/'+self.order.order_no+'/replace/',
            {'operation_id':str(uuid.uuid4()), 'outgoing_member_id':self.member.pk,
             'incoming_player_id':self.incoming.pk, 'reason':'real admin lock regression'},
            content_type='application/json', HTTP_X_STAFF_ACTOR=str(self.actor.pk),
            HTTP_X_CSRFTOKEN=self.c.cookies['csrftoken'].value)
        return {'status':response.status_code, 'body':response.json()}

    def ban(self, profile, actor):
        obj = ClientProfile.objects.get(pk=profile.pk)
        obj.account_status = ClientProfile.ACCOUNT_STATUS_BANNED
        obj.account_suspended_until = None
        obj.account_restriction_reason = 'real Admin restriction'
        ClientProfileAdmin(ClientProfile, admin.site).save_model(SimpleNamespace(user=actor), obj, SimpleNamespace(), True)

    def worker(self, pids, name, fn):
        connections.close_all()
        try:
            pids[name] = self.limits()
            def observe(execute, sql, params, many, context):
                if 'FOR ' in sql and '"auth_user"' in sql:
                    print('FIX2 real User lock SQL:', json.dumps({'test':self.id(), 'worker':name,
                        'pid':pids[name], 'clause':sql[sql.rfind(' WHERE '):], 'ids':params}, default=str))
                return execute(sql, params, many, context)
            with connection.execute_wrapper(observe):
                return fn()
        except Exception as exc:
            return {'error_type':type(exc).__name__, 'error':str(exc)}
        finally:
            connections.close_all()

    def unchanged(self):
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 1)
        self.assertFalse(StaffRosterChange.objects.filter(order=self.order).exists())
        self.assertFalse(StaffServiceSegment.objects.filter(order=self.order).exists())
        self.assertFalse(Operation.objects.filter(action='operations.replace_roster').exists())

    def assert_banned(self, profile):
        profile.refresh_from_db(); self.incoming.refresh_from_db()
        self.assertEqual(profile.account_status, ClientProfile.ACCOUNT_STATUS_BANNED)
        self.assertFalse(self.incoming.is_online)
        self.assertEqual(AccountRestrictionLog.objects.filter(profile=profile, to_status='banned').count(), 1)

    def test_roster_first_real_admin_commits_after_expiry_without_deadlock(self):
        self.roster_first()

    def test_direct_service_roster_first_real_admin_commits_and_offlines(self):
        self.roster_first(direct=True)

    def replace_native(self):
        from rest_framework.exceptions import APIException
        from .staff_roster import replace_order_member
        try:
            result = replace_order_member(order_no=self.order.order_no, outgoing_member_id=self.member.pk,
                incoming_player_id=self.incoming.pk, operator=self.actor, reason='direct real Admin regression')
            return {'status':200, 'body':result}
        except APIException as exc:
            return {'status':exc.status_code}

    def roster_first(self, direct=False):
        profile = self.expired_profile()
        admin_actor = get_user_model().objects.create_superuser('fix2-admin', password='synthetic-unused')
        at_gate = Event(); release = Event(); writer_entered = Event(); pids = {}
        from apps.accounts.access import ensure_account_operational as actual_gate
        def gate(user):
            if user.pk == self.incoming.user_id:
                at_gate.set()
                if not release.wait(6): raise AssertionError('Roster scheduling timed out')
            return actual_gate(user)
        def writer():
            writer_entered.set()
            with transaction.atomic(): self.ban(profile, admin_actor)
            return {'ok':True}
        with patch('apps.accounts.access.ensure_account_operational', side_effect=gate):
            with ThreadPoolExecutor(max_workers=2) as pool:
                rf = pool.submit(self.worker, pids, 'roster', self.replace_native if direct else self.replace_http)
                try:
                    self.assertTrue(at_gate.wait(4))
                    wf = pool.submit(self.worker, pids, 'admin', writer)
                    self.assertTrue(writer_entered.wait(3))
                    self.wait_for_lock(pids['admin'], pids['roster'])
                finally: release.set()
                results = {'roster':rf.result(timeout=14), 'admin':wf.result(timeout=14)}
        print('FIX2 serial roster-first:', json.dumps(results))
        self.assertNotIn('error_type', results['admin'], 'Real Admin must not deadlock/rollback')
        self.assertNotIn('error_type', results['roster'], 'Roster must not deadlock')
        self.assertEqual(results['roster']['status'], 200)
        self.assertTrue(results['admin']['ok'])
        self.assert_banned(profile)
        self.assertEqual(AccountRestrictionLog.objects.filter(profile=profile, to_status='active', operator=None).count(), 1)
        self.member.refresh_from_db(); self.assertFalse(self.member.is_active)
        self.assertEqual(self.order.order_players.get().player_id, self.incoming.pk)
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 2)
        self.assertEqual(StaffServiceSegment.objects.filter(order=self.order).count(), 2)
        self.assertEqual(StaffRosterChange.objects.get(order=self.order).operator_id, self.actor.pk)
        if direct:
            self.assertFalse(Operation.objects.filter(action='operations.replace_roster').exists())
        else:
            op = Operation.objects.get(action='operations.replace_roster')
            self.assertEqual((op.status, op.actor_id), ('succeeded', self.actor.pk))

    def test_real_admin_first_ban_commits_before_http_and_rejects_all_writes(self):
        self.admin_first()

    def test_real_admin_first_actor_equals_recipient_preserves_restriction(self):
        from apps.staff_console.permissions import PERMISSIONS
        self.actor = self.incoming.user
        StaffAccount.objects.create(user=self.actor, display_name='recipient worker', permissions=list(PERMISSIONS))
        self.c.force_login(self.actor)
        self.assertEqual(self.actor.pk, self.incoming.user_id)
        self.assertFalse(self.actor.is_staff)  # real restriction gate must run
        self.admin_first()

    def test_direct_service_real_admin_first_ban_rejects_without_history(self):
        self.admin_first(direct=True)

    def admin_first(self, direct=False):
        profile = self.expired_profile()
        admin_actor = get_user_model().objects.create_superuser('fix2-admin', password='synthetic-unused')
        locked = Event(); release = Event(); roster_entered = Event(); pids = {}
        def writer():
            with transaction.atomic():
                self.ban(profile, admin_actor)
                locked.set()
                if not release.wait(6): raise AssertionError('Admin scheduling timed out')
            return {'ok':True}
        def roster():
            roster_entered.set()
            return self.replace_native() if direct else self.replace_http()
        with ThreadPoolExecutor(max_workers=2) as pool:
            wf = pool.submit(self.worker, pids, 'admin', writer)
            try:
                self.assertTrue(locked.wait(4))
                rf = pool.submit(self.worker, pids, 'roster', roster)
                self.assertTrue(roster_entered.wait(3))
                row = self.wait_for_lock(pids['roster'], pids['admin'])
                self.assertEqual(row[1], 'advisory')
            finally: release.set()
            results = {'admin':wf.result(timeout=14), 'roster':rf.result(timeout=14)}
        print('FIX2 serial admin-first:', json.dumps(results))
        self.assertNotIn('error_type', results['admin'])
        self.assertNotIn('error_type', results['roster'])
        self.assertTrue(results['admin']['ok'])
        self.assertEqual(results['roster']['status'], 423)
        self.assert_banned(profile)
        self.assertFalse(AccountRestrictionLog.objects.filter(profile=profile, to_status='active').exists())
        self.unchanged()

    def test_gift_opening_writer_operator_fk_and_http_actor_do_not_invert(self):
        from apps.common.gift_opening import gift_opening_write
        from apps.gifts.models import Gift, PlayerGiftConfigAudit
        from apps.gifts.services.configuration import initialize_configs
        self.actor.is_staff = True; self.actor.is_superuser = True
        self.actor.save(update_fields=['is_staff', 'is_superuser'])
        gift = Gift.objects.create(name='lock-order gift', price_diamonds=1)
        writer_locked = Event(); release = Event(); roster_entered = Event(); pids = {}
        def writer():
            with gift_opening_write():
                writer_locked.set()
                if not release.wait(6): raise AssertionError('Gift writer scheduling timed out')
                created = initialize_configs(actor=self.actor, players=[self.incoming], gifts=[gift], reason='real gift audit FK')
                # Force the actual deferred operator FK check before releasing G.
                with connection.cursor() as cursor: cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
            return {'created':created}
        def roster():
            roster_entered.set()
            return self.replace_http()
        with ThreadPoolExecutor(max_workers=2) as pool:
            wf = pool.submit(self.worker, pids, 'gift', writer)
            try:
                self.assertTrue(writer_locked.wait(4))
                rf = pool.submit(self.worker, pids, 'roster', roster)
                self.assertTrue(roster_entered.wait(3))
                self.wait_for_lock(pids['roster'], pids['gift'])
            finally: release.set()
            results = {'gift':wf.result(timeout=14), 'roster':rf.result(timeout=14)}
        print('FIX2 gift actor-FK serial:', json.dumps(results))
        self.assertNotIn('error_type', results['gift'])
        self.assertNotIn('error_type', results['roster'])
        self.assertEqual(results['gift']['created'], 1)
        self.assertEqual(results['roster']['status'], 200)
        self.assertEqual(PlayerGiftConfigAudit.objects.filter(actor=self.actor, config__gift=gift).count(), 1)
        self.assertEqual(Operation.objects.get(action='operations.replace_roster').actor_id, self.actor.pk)

    def test_gift_authorization_sorted_users_and_http_actor_do_not_invert(self):
        from apps.gifts.models import Gift
        from apps.gifts.services.purchases import lock_authorization
        # Reverse PK direction: the employee was created after the recipient.
        self.actor = get_user_model().objects.create_user('fix2-later-worker')
        from apps.staff_console.permissions import PERMISSIONS
        StaffAccount.objects.create(user=self.actor, display_name='late worker', permissions=list(PERMISSIONS))
        self.c.force_login(self.actor)
        self.assertGreater(self.actor.pk, self.incoming.user_id)
        gift = Gift.objects.create(name='authorization-lock gift', price_diamonds=1)
        locked = Event(); release = Event(); roster_entered = Event(); pids = {}
        def gift_authorizer():
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=self.incoming.user_id)
                locked.set()
                if not release.wait(6): raise AssertionError('Authorization scheduling timed out')
                current, selected = lock_authorization(self.actor, gift.code, self.incoming.pk)
            return {'user':current.pk, 'gift':selected.pk}
        def roster():
            roster_entered.set()
            return self.replace_http()
        with ThreadPoolExecutor(max_workers=2) as pool:
            gf = pool.submit(self.worker, pids, 'gift', gift_authorizer)
            try:
                self.assertTrue(locked.wait(4))
                rf = pool.submit(self.worker, pids, 'roster', roster)
                self.assertTrue(roster_entered.wait(3))
                self.wait_for_lock(pids['roster'], pids['gift'])
            finally: release.set()
            results = {'gift':gf.result(timeout=14), 'roster':rf.result(timeout=14)}
        print('FIX2 sorted-user serial:', json.dumps(results))
        self.assertNotIn('error_type', results['gift'])
        self.assertNotIn('error_type', results['roster'])
        self.assertEqual(results['gift']['user'], self.actor.pk)
        self.assertEqual(results['roster']['status'], 200)
        self.assertEqual(Operation.objects.get(action='operations.replace_roster').actor_id, self.actor.pk)

    def test_real_application_approval_shares_gift_before_actor_boundary(self):
        from apps.common.gift_opening import gift_opening_write
        from apps.gifts.models import Gift, PlayerGiftConfig, PlayerGiftConfigAudit
        from apps.gifts.services.configuration import initialize_configs
        from apps.players.models import Player
        self.actor.is_staff = True; self.actor.is_superuser = True
        self.actor.save(update_fields=['is_staff', 'is_superuser'])
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        image = io.BytesIO(); Image.new('RGB', (2, 2), (1, 2, 3)).save(image, format='PNG')
        gift = Gift.objects.create(name='approval-lock gift', price_diamonds=1, is_active=True,
            image=SimpleUploadedFile('fix2-approval.png', image.getvalue(), content_type='image/png'))
        self.addCleanup(gift.image.delete, save=False)
        locked = Event(); release = Event(); entered = Event(); pids = {}
        def writer():
            with gift_opening_write():
                locked.set()
                if not release.wait(6): raise AssertionError('Approval gift scheduling timed out')
                count = initialize_configs(actor=self.actor, players=[self.incoming], gifts=[gift], reason='actual operator FK')
                with connection.cursor() as cursor: cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
            return {'created':count}
        def approval():
            entered.set()
            response = self.c.post('/staff/api/operations/applications/'+str(self.application.pk)+'/review/',
                {'operation_id':str(uuid.uuid4()), 'decision':'approve', 'reason':'real approval lock compatibility'},
                content_type='application/json', HTTP_X_STAFF_ACTOR=str(self.actor.pk),
                HTTP_X_CSRFTOKEN=self.c.cookies['csrftoken'].value)
            return {'status':response.status_code, 'body':response.json()}
        with ThreadPoolExecutor(max_workers=2) as pool:
            wf = pool.submit(self.worker, pids, 'gift', writer)
            try:
                self.assertTrue(locked.wait(4))
                af = pool.submit(self.worker, pids, 'approval', approval)
                self.assertTrue(entered.wait(3))
                self.wait_for_lock(pids['approval'], pids['gift'])
            finally: release.set()
            results = {'gift':wf.result(timeout=14), 'approval':af.result(timeout=14)}
        print('FIX2 approval actor-FK serial:', json.dumps(results))
        self.assertNotIn('error_type', results['gift'])
        self.assertNotIn('error_type', results['approval'])
        self.assertEqual(results['gift']['created'], 1)
        self.assertEqual(results['approval']['status'], 200)
        self.application.refresh_from_db()
        self.assertEqual((self.application.status, self.application.reviewed_by_id), ('approved', self.actor.pk))
        approved = Player.objects.get(user_id=self.application.user_id)
        self.assertTrue(PlayerGiftConfig.objects.filter(player=approved, gift=gift).exists())
        self.assertEqual(PlayerGiftConfigAudit.objects.filter(actor=self.actor, config__gift=gift).count(), 1)
        self.assertEqual(Operation.objects.get(action='operations.review_applications').actor_id, self.actor.pk)

    def test_actor_disabled_during_gift_wait_is_rechecked_before_audit(self):
        from apps.common.gift_opening import gift_opening_write
        entered = Event(); pids = {}
        def roster():
            entered.set()
            return self.replace_http()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with gift_opening_write():
                blocker = self.limits()
                rf = pool.submit(self.worker, pids, 'roster', roster)
                self.assertTrue(entered.wait(3))
                self.wait_for_lock(pids['roster'], blocker)
                account = StaffAccount.objects.select_for_update().get(user=self.actor)
                account.enabled = False; account.save(update_fields=['enabled'])
            result = rf.result(timeout=14)
        print('FIX2 actor revoked during opening wait:', json.dumps(result))
        self.assertNotIn('error_type', result)
        self.assertEqual(result['status'], 403)
        self.unchanged()

    def test_real_completion_operator_fk_commits_before_waiting_http_roster(self):
        from apps.orders.services import start_timer, complete_order
        from apps.earnings import settlements
        from apps.earnings.models import PlayerEarning
        t0 = timezone.now() + timedelta(seconds=1)
        with patch('django.utils.timezone.now', return_value=t0):
            self.order = start_timer(self.order, self.original, self.actor)
        locked = Event(); release = Event(); entered = Event(); pids = {}
        actual_earnings = settlements.create_order_earnings
        def earnings(*args, **kwargs):
            locked.set()
            if not release.wait(6): raise AssertionError('Completion scheduling timed out')
            return actual_earnings(*args, **kwargs)
        def completion():
            complete_order(self.order, self.original, self.actor)
            return {'ok':True}
        def roster():
            entered.set()
            return self.replace_http()
        with patch('apps.earnings.signals.create_order_earnings', side_effect=earnings), patch('django.utils.timezone.now', return_value=t0+timedelta(seconds=3600)):
            with ThreadPoolExecutor(max_workers=2) as pool:
                cf = pool.submit(self.worker, pids, 'completion', completion)
                try:
                    self.assertTrue(locked.wait(4))
                    rf = pool.submit(self.worker, pids, 'roster', roster)
                    self.assertTrue(entered.wait(3))
                    self.wait_for_lock(pids['roster'], pids['completion'])
                finally: release.set()
                results = {'completion':cf.result(timeout=14), 'roster':rf.result(timeout=14)}
        print('FIX2 completion operator-FK serial:', json.dumps(results))
        self.assertNotIn('error_type', results['completion'])
        self.assertNotIn('error_type', results['roster'])
        self.assertTrue(results['completion']['ok'])
        self.assertEqual(results['roster']['status'], 400)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, self.order.STATUS_COMPLETED)
        self.assertEqual(PlayerEarning.objects.filter(order=self.order).count(), 1)
        self.unchanged()
