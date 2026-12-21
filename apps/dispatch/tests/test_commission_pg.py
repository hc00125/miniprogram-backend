"""Observe real PostgreSQL waits; catalogue writers commit normally."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event

from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test import Client, RequestFactory, TransactionTestCase

from apps.catalog.models import Package, PackageSpec
from apps.dispatch.models import DispatchReceipt
from apps.dispatch.tests.test_commission_preview import CommissionFixtures
from apps.earnings.models import PlayerEarning, WalletLedger
from apps.orders.models import Order, OrderItem, OrderPlayer, OrderStatusLog
from apps.staff_console.models import Operation


class CommissionPGTests(CommissionFixtures, TransactionTestCase):
    def worker(self, data, pids):
        connections.close_all()
        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_backend_pid()')
                pids.put(cursor.fetchone()[0])
            client = Client(enforce_csrf_checks=True)
            for name, cookie in self.client.cookies.items():
                client.cookies[name] = cookie.value
            response = self.post('orders', data, client=client)
            return response.status_code, response.json()
        finally:
            connections.close_all()

    def wait_for_real_block(self, worker_pid, writer_pid, table):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                # pg_stat_activity otherwise retains a transaction-level cached
                # snapshot from before the worker reached SELECT FOR UPDATE.
                cursor.execute('SELECT pg_stat_clear_snapshot()')
                cursor.execute('SELECT l.locktype, l.mode, l.granted, a.wait_event_type, a.wait_event, '
                    'a.query, pg_blocking_pids(l.pid) FROM pg_locks l '
                    'JOIN pg_stat_activity a ON a.pid=l.pid WHERE l.pid=%s AND NOT l.granted', [worker_pid])
                rows = cursor.fetchall()
            if any(writer_pid in row[-1] and table in row[-2] and 'FOR UPDATE' in row[-2] for row in rows):
                evidence = {'worker_pid': worker_pid, 'writer_pid': writer_pid, 'ungranted_locks': rows}
                print('COMMISSION_PG_WAIT ' + json.dumps(evidence, ensure_ascii=False, default=str))
                return evidence
            Event().wait(.01)  # polling is not evidence; the actual ungranted lock is
        self.fail('未观察到派单等待真实目录写事务的PG锁')

    def assert_no_partial_dispatch(self):
        for model in (Order, OrderItem, OrderPlayer, OrderStatusLog, DispatchReceipt,
                Operation, PlayerEarning, WalletLedger):
            self.assertFalse(model.objects.exists(), model.__name__)

    def test_admin_spec_rate_write_commits_then_waiting_dispatch_rechecks(self):
        actor = get_user_model().objects.create_superuser('commission-rate-admin',
            'synthetic@example.invalid', 'synthetic-admin-password')
        client = Client(enforce_csrf_checks=True)
        client.force_login(actor)
        url = '/admin/catalog/packagespec/' + str(self.spec.pk) + '/change/'
        response = client.get(url)
        self.assertEqual(response.status_code, 200, response.content[:1000])
        request = RequestFactory().get(url)
        request.user = actor
        form = admin.site._registry[PackageSpec].get_form(request, self.spec)(instance=self.spec)
        values = {key: ('' if value is None else value) for key, value in form.initial.items()}
        values.update(commission_rate='25.00', csrfmiddlewaretoken=client.cookies['csrftoken'].value,
            _save='保存')
        data = self.payload()
        quoted = self.quoted(data)
        submission = self.submission(data, quoted)
        pids = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                # This is the real ModelAdmin change view and its real audit,
                # nested only to keep the catalogue transaction observable.
                response = client.post(url, values)
                self.assertEqual(response.status_code, 302, response.context and response.context.get('errors'))
                self.assertEqual(PackageSpec.objects.get(pk=self.spec.pk).commission_rate, 25)
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    writer_pid = cursor.fetchone()[0]
                future = pool.submit(self.worker, submission, pids)
                worker_pid = pids.get(timeout=10)
                self.wait_for_real_block(worker_pid, writer_pid, PackageSpec._meta.db_table)
            result = future.result(timeout=20)
        self.assertEqual(result[0], 409, result)
        self.spec.refresh_from_db()
        self.assertEqual((self.spec.price, self.spec.commission_rate), (50, 25))
        audit = LogEntry.objects.filter(user=actor, object_id=str(self.spec.pk)).get()
        self.assertEqual(json.loads(audit.change_message), [{'changed': {'fields': [
            str(PackageSpec._meta.get_field('commission_rate').verbose_name)]}}])
        self.assert_no_partial_dispatch()
        fresh = self.quoted(data)
        self.assertEqual(fresh['total_amount_yuan'], quoted['total_amount_yuan'])
        self.assertEqual(fresh['settlement_preview']['commission_fish'], '250.00')
        self.assertNotEqual(fresh['quote_version'], quoted['quote_version'])
        submission['quote_version'] = fresh['quote_version']
        response = self.post('orders', submission)
        self.assertEqual(response.status_code, 201, response.content)
        print('COMMISSION_ADMIN_RACE_RESULT ' + json.dumps({'admin_status': 302,
            'dispatch_status': result[0], 'same_key_fresh_quote_status': response.status_code,
            'rate': str(self.spec.commission_rate), 'price': str(self.spec.price)}, ensure_ascii=False))

    def test_package_lock_wait_rechecks_no_spec_purchase_rate(self):
        self.spec.delete()
        self.package.commission_rate = 16
        self.package.save(update_fields=['commission_rate'])
        data = self.payload()
        data.pop('spec_id')
        quoted = self.quoted(data)
        submission = self.submission(data, quoted)
        pids = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                package = Package.objects.select_for_update().get(pk=self.package.pk)
                package.commission_rate = 0
                package.save(update_fields=['commission_rate'])
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    writer_pid = cursor.fetchone()[0]
                future = pool.submit(self.worker, submission, pids)
                self.wait_for_real_block(pids.get(timeout=10), writer_pid, Package._meta.db_table)
            result = future.result(timeout=20)
        self.assertEqual(result[0], 409, result)
        self.assert_no_partial_dispatch()
        self.package.refresh_from_db()
        self.assertEqual(self.package.commission_rate, 0)
        self.assertEqual(self.quoted(data)['settlement_preview']['commission_fish'], '0.00')
