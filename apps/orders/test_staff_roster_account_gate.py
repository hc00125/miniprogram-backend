"""Real PG account policy at the incoming roster commitment boundary."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
import time

from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.exceptions import APIException
from apps.accounts.models import ClientProfile, AccountRestrictionLog
from . import test_staff_roster as fixtures
from .staff_roster import replace_order_member
from .staff_roster_models import StaffRosterChange, StaffServiceSegment
from .models import OrderPlayer


class AccountGateTests(TestCase):
    setUp = fixtures.StaffRosterTests.setUp
    player = fixtures.StaffRosterTests.player

    def replace(self):
        return replace_order_member(order_no=self.order.order_no, outgoing_member_id=self.member.pk,
            incoming_player_id=self.c.pk, operator=self.actor, reason='account gate regression')

    def profile(self, status, until=None):
        return ClientProfile.objects.create(user=self.c.user, nickname='gate', openid='gate-test',
            account_status=status, account_suspended_until=until)

    def unchanged(self):
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(), 1)
        self.assertFalse(StaffRosterChange.objects.filter(order=self.order).exists())
        self.assertFalse(StaffServiceSegment.objects.filter(order=self.order).exists())

    def test_banned_incoming_is_rejected_without_history_writes(self):
        self.profile(ClientProfile.ACCOUNT_STATUS_BANNED)
        with self.assertRaises(APIException): self.replace()
        self.unchanged()

    def test_suspended_incoming_is_rejected_without_history_writes(self):
        self.profile(ClientProfile.ACCOUNT_STATUS_SUSPENDED, timezone.now()+timedelta(hours=1))
        with self.assertRaises(APIException): self.replace()
        self.unchanged()

    def test_inactive_user_is_rejected_without_history_writes(self):
        get_user_model().objects.filter(pk=self.c.user_id).update(is_active=False)
        with self.assertRaises(APIException): self.replace()
        self.unchanged()

    def test_expired_suspension_uses_existing_restore_and_system_log(self):
        p=self.profile(ClientProfile.ACCOUNT_STATUS_SUSPENDED, timezone.now()-timedelta(seconds=1))
        self.replace();p.refresh_from_db()
        self.assertEqual(p.account_status, ClientProfile.ACCOUNT_STATUS_ACTIVE)
        self.assertEqual(AccountRestrictionLog.objects.filter(profile=p, to_status='active').count(), 1)
        self.assertEqual(self.order.order_players.get().player_id, self.c.pk)

    def test_active_profile_is_admitted(self):
        self.profile(ClientProfile.ACCOUNT_STATUS_ACTIVE);self.replace()
        self.assertEqual(self.order.order_players.get().player_id, self.c.pk)

    def test_legacy_player_without_linked_user_keeps_existing_eligibility(self):
        from apps.players.models import Player
        Player.objects.filter(pk=self.c.pk).update(user=None)
        self.replace()
        self.assertEqual(self.order.order_players.get().player_id,self.c.pk)

    def test_historical_user_without_profile_is_admitted(self):
        self.assertFalse(ClientProfile.objects.filter(user_id=self.c.user_id).exists());self.replace()
        self.assertEqual(self.order.order_players.get().player_id, self.c.pk)


class AccountGatePGTests(TransactionTestCase):
    setUp = fixtures.StaffRosterTests.setUp
    player = fixtures.StaffRosterTests.player
    replace = AccountGateTests.replace
    unchanged = AccountGateTests.unchanged

    def test_ban_committed_while_waiting_for_profile_lock_is_visible(self):
        self.ban_race()

    def test_admin_ban_profile_then_player_write_has_no_lock_inversion(self):
        self.ban_race(update_presence=True)

    def ban_race(self, update_presence=False):
        p=ClientProfile.objects.create(user=self.c.user, nickname='lock-gate', openid='lock-gate')
        entered=Event();pid=[]
        def worker():
            connections.close_all()
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SET lock_timeout TO %s', ['8s'])
                    cursor.execute('SELECT pg_backend_pid()');pid.append(cursor.fetchone()[0])
                entered.set()
                try:self.replace();return 'admitted'
                except APIException:return 'rejected'
            finally:connections.close_all()
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with transaction.atomic():
                    ClientProfile.objects.select_for_update().get(pk=p.pk)
                    future=pool.submit(worker)
                    self.assertTrue(entered.wait(3))
                    deadline=time.monotonic()+3;blocked=False
                    while time.monotonic()<deadline:
                        with connection.cursor() as cursor:
                            cursor.execute('SELECT wait_event_type, pg_blocking_pids(pid) FROM pg_stat_activity WHERE pid=%s',[pid[0]])
                            row=cursor.fetchone()
                        if row and row[0]=='Lock' and row[1]:blocked=True;break
                        if future.done():break
                        time.sleep(.01)
                    self.assertTrue(blocked, 'incoming must actually wait on the locked account profile, not pass a stale read')
                    print('FIX S1 actual PG wait_event_type:',row[0],'blocking_pids:',row[1])
                    ClientProfile.objects.filter(pk=p.pk).update(account_status=ClientProfile.ACCOUNT_STATUS_BANNED)
                    if update_presence:
                        # The real ClientProfileAdmin.save_model writes profile,
                        # then forces its Player offline in the same transaction.
                        from apps.players.models import Player
                        from django.db import OperationalError
                        with connection.cursor() as cursor:
                            cursor.execute('SET LOCAL lock_timeout TO %s',['1500ms'])
                        try:Player.objects.filter(pk=self.c.pk).update(is_online=False)
                        except OperationalError as exc:
                            raise AssertionError('profile -> player ban writer blocked by inverted roster locks') from exc
                self.assertEqual(future.result(timeout=10),'rejected')
            finally:
                if 'future' in locals():future.result(timeout=10)
        p.refresh_from_db();self.assertEqual(p.account_status,ClientProfile.ACCOUNT_STATUS_BANNED)
        self.unchanged()
