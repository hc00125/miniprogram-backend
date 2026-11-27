"""Recovery and existing targeted/renewal paths, without new business rules."""
import json
from decimal import Decimal
import uuid
from django.contrib.auth import get_user_model
from django.test import Client, TransactionTestCase

from apps.dispatch.models import DispatchReceipt
from apps.dispatch.tests.test_commission_preview import CommissionFixtures
from apps.earnings.models import PlayerEarning, WalletLedger
from apps.orders import services
from apps.orders.models import Order
from apps.players.models import Player, PlayerServiceListing
from apps.staff_console.models import Operation, StaffAccount


class DropCommittedResponseClient(Client):
    drop_next_creation = True

    def request(self, **request):
        response = super().request(**request)
        if (self.drop_next_creation and request.get('PATH_INFO') == '/staff/api/dispatch/orders/'
                and response.status_code == 201):
            self.drop_next_creation = False
            raise TimeoutError('合成客户端丢弃已提交响应')
        return response


class CommissionCompatibilityTests(CommissionFixtures, TransactionTestCase):
    def create_public(self):
        data = self.payload()
        submission = self.submission(data, self.quoted(data))
        response = self.post('orders', submission)
        self.assertEqual(response.status_code, 201, response.content)
        return Order.objects.get(order_no=response.json()['order_no']), submission

    def named_player(self):
        return Player.objects.create(user=get_user_model().objects.create_user(username='commission-compatible-player'),
            name='合成高档陪玩', player_type=self.high, status=Player.STATUS_APPROVED, is_online=True)

    def test_lost_committed_response_recovers_original_key_after_catalog_changes(self):
        data = self.payload()
        submission = self.submission(data, self.quoted(data))
        client = DropCommittedResponseClient(enforce_csrf_checks=True)
        for name, cookie in self.client.cookies.items():
            client.cookies[name] = cookie.value
        with self.assertRaisesRegex(TimeoutError, '已提交响应'):
            self.post('orders', submission, client=client)
        order = Order.objects.get()
        receipt = DispatchReceipt.objects.get()
        old_sources = order.commission_sources_snapshot
        self.spec.name = '后来改目录名称'
        self.spec.price = 999
        self.spec.commission_rate = Decimal('99')
        self.spec.save(update_fields=['name', 'price', 'commission_rate'])
        self.package.name = '后来改商品名'
        self.package.save(update_fields=['name'])
        recovered = self.client.get('/staff/api/dispatch/submissions/' + submission['request_key'] + '/')
        self.assertEqual(recovered.status_code, 200, recovered.content)
        self.assertEqual(recovered.json()['order_no'], order.order_no)
        self.assertEqual(recovered.json()['spec_name'], '六套五弹+完整娱乐规格')
        replay = self.post('orders', submission)
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertEqual(replay.json()['order_no'], order.order_no)
        order.refresh_from_db()
        self.assertEqual(order.commission_sources_snapshot, old_sources)
        self.assertEqual((order.total_amount, order.commission_rate_snapshot, receipt.received_amount), (100, 16, 100))
        self.assertEqual((Order.objects.count(), DispatchReceipt.objects.count(), Operation.objects.count()), (1, 1, 1))
        self.assertEqual(self.post('orders', dict(submission, boss_note='改变原意图')).status_code, 409)
        other = get_user_model().objects.create_user(username='commission-other-actor')
        StaffAccount.objects.create(user=other, display_name='其他合成客服', permissions=self.account.permissions)
        other_client = Client(enforce_csrf_checks=True)
        other_client.force_login(other)
        other_client.get('/staff/')
        self.assertEqual(other_client.get('/staff/api/dispatch/submissions/' + submission['request_key'] + '/').status_code, 404)
        self.assertEqual(self.post('orders', submission, client=other_client, actor=other).status_code, 409)
        self.account.permissions = ['staff_console.access_console']
        self.account.save(update_fields=['permissions'])
        self.assertEqual(self.post('orders', submission).status_code, 403)
        wage, = self.finish(order)
        self.assertEqual((wage.commission_rate, wage.commission_amount, wage.net_amount), (16, 160, 840))
        print('COMMISSION_LOST_RESPONSE_RECOVERY ' + json.dumps({
            'request_key': submission['request_key'], 'order_no': order.order_no,
            'recovery_status': recovered.status_code, 'replay_status': replay.status_code,
            'frozen_rate': str(wage.commission_rate), 'net_fish': str(wage.net_amount)}, ensure_ascii=False))

    def test_targeted_signed_rate_quote_and_original_replay_remain_unchanged(self):
        player = self.named_player()
        listing = PlayerServiceListing.objects.create(player=player, spec=self.spec,
            status=PlayerServiceListing.STATUS_APPROVED, is_available=True)
        data = {'customer_ref': 'customer:' + str(self.customer.pk), 'listing_id': listing.pk,
            'hours': 2, 'game_id': '', 'boss_note': ''}
        quote = self.post('targeted/quote', data)
        self.assertEqual(quote.status_code, 200, quote.content)
        old = quote.json()
        self.assertNotIn('settlement_preview', old)
        self.assertEqual(Decimal(old['commission_rate']), 16)
        self.spec.commission_rate = 25
        self.spec.save(update_fields=['commission_rate'])
        submission = self.submission(data, old)
        self.assertEqual(self.post('targeted/orders', submission).status_code, 409)
        self.assertFalse(Order.objects.exists())
        fresh = self.post('targeted/quote', data).json()
        submission['quote_version'] = fresh['quote_version']
        response = self.post('targeted/orders', submission)
        self.assertEqual(response.status_code, 201, response.content)
        order = Order.objects.get(order_no=response.json()['order_no'])
        self.assertEqual(order.commission_rate_snapshot, 25)
        self.spec.commission_rate = 99
        self.spec.save(update_fields=['commission_rate'])
        replay = self.post('targeted/orders', submission)
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertEqual(replay.json()['order_no'], order.order_no)
        from apps.orders.designations import accept_designation
        accept_designation(order.order_no, player)
        order.refresh_from_db()
        order = services.start_timer(order, player)
        order = services.complete_order(order, player)
        wage = PlayerEarning.objects.get(order=order)
        self.assertEqual((wage.commission_rate, wage.commission_amount, wage.net_amount), (25, 250, 750))

    def test_original_offline_renewal_and_cumulative_hours_keep_frozen_rate(self):
        self.account.permissions = self.account.permissions + ['staff_console.adjust_renewals']
        self.account.save(update_fields=['permissions'])
        root, submission = self.create_public()
        player = self.named_player()
        root = services.grab_order(root.order_no, player)
        self.spec.commission_rate = 99
        self.spec.price = 999
        self.spec.save(update_fields=['price', 'commission_rate'])
        path = 'orders/' + root.order_no
        quote = self.post(path + '/renewal-quote', {'units': 1})
        self.assertEqual(quote.status_code, 200, quote.content)
        q = quote.json()
        request = {'operation_id': str(uuid.uuid4()), 'units': 1, 'quote_version': q['quote_version'],
            'received': True, 'received_amount_yuan': q['total_amount_yuan'], 'receipt_note': '合成原商品续单'}
        response = self.post(path + '/renewals', request)
        self.assertEqual(response.status_code, 201, response.content)
        child = root.renewal_orders.get()
        self.assertEqual((child.total_amount, child.booked_hours, child.commission_rate_snapshot), (100, 2, 16))
        self.assertEqual(child.order_players.get().commission_rate_snapshot, 16)
        # Cumulative input excludes the original two hours, as in the shipped API.
        preview = self.post(path + '/renewal-total-preview', {'target_hours': '3'})
        self.assertEqual(preview.status_code, 200, preview.content)
        total = preview.json()
        self.assertTrue(total['can_submit'], total)
        self.assertEqual(total['additional_payment_yuan'], '50.00')
        total_request = {'operation_id': str(uuid.uuid4()), 'target_hours': '3',
            'quote_version': total['quote_version'], 'reason': '合成累计续单3小时',
            'service_unperformed_confirmed': True, 'refund_unpaid_confirmed': True,
            'received': True, 'received_amount_yuan': '50.00', 'receipt_note': '合成新增1小时'}
        result = self.post(path + '/renewal-total-adjustments', total_request)
        self.assertEqual(result.status_code, 201, result.content)
        replay = self.post(path + '/renewal-total-adjustments', total_request)
        self.assertEqual(replay.status_code, 200, replay.content)
        root.refresh_from_db()
        root = services.start_timer(root, player)
        services.complete_order(root, player)
        wage = PlayerEarning.objects.get(order=root)
        self.assertEqual((wage.gross_amount, wage.commission_rate, wage.commission_amount, wage.net_amount),
            (2500, 16, 400, 2100))
        self.assertEqual(WalletLedger.objects.get(reference_type='earning', reference_id=wage.pk).delta, 2100)
