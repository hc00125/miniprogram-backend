"""Persistent DB default and real reverse/forward migration on disposable PG."""
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from .models import OrderPlayer


class RosterDefaultMigrationTests(TransactionTestCase):
    def column_default(self):
        with connection.cursor() as cursor:
            cursor.execute('SELECT column_default FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=%s AND column_name=%s',
                [OrderPlayer._meta.db_table,OrderPlayer._meta.get_field('is_active').column])
            return cursor.fetchone()

    def test_default_is_persistent_at_0029_commit_and_full_reverse_is_valid(self):
        executor=MigrationExecutor(connection);leaves=executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([('orders','0028_order_commission_policy_and_more')])
            self.assertIsNone(self.column_default())
            executor=MigrationExecutor(connection)
            name='0029_staffrosterchange_alter_orderplayer_options_and_more'
            self.assertTrue(executor.loader.get_migration('orders',name).atomic)
            executor.migrate([('orders',name)])
            self.assertEqual(self.column_default(),('true',),'Python default does not protect old INSERT after migration commit')
            executor=MigrationExecutor(connection)
            executor.migrate([('orders','0028_order_commission_policy_and_more')])
            self.assertIsNone(self.column_default())
        finally:
            MigrationExecutor(connection).migrate(leaves)
