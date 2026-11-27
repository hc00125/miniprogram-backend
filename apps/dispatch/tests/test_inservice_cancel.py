"""Synthetic PG/API coverage for staff cancellation while service is active."""
import uuid
from datetime import timedelta
from django.test import TestCase
from django.utils import timezone
from apps.orders.models import Order, OrderPlayer, OrderStatusLog
from apps.orders.staff_roster_models import StaffServiceSegment
from apps.staff_console.tests import test_business
from apps.dispatch.tests import test_cancellations, test_cancel_zero_renewal


class InServicePublicTests(TestCase):
    setUp = test_business.BusinessTests.setUp
    post = test_business.BusinessTests.post
    dispatch_payload = test_business.BusinessTests.dispatch_payload
    player = test_business.BusinessTests.player
    financial_snapshot = test_cancellations.DispatchCancellationTests.financial_snapshot

    def test_cancel_preserves_completed_member_history_without_segments(self):
        order_no=self.post('/staff/api/dispatch/orders/',self.dispatch_payload()).json()['order_no']
        order=Order.objects.get(order_no=order_no)
        now=timezone.now()
        Order.objects.filter(pk=order.pk).update(status=Order.STATUS_IN_PROGRESS,timer_started_at=now-timedelta(minutes=3))
        finished=OrderPlayer.objects.create(order=order,player=self.player('history-finished'),status='已完成')
        pending=OrderPlayer.objects.create(order=order,player=self.player('history-active'))
        self.assertFalse(StaffServiceSegment.objects.filter(order=order).exists())
        response=self.post('/staff/api/dispatch/orders/'+order_no+'/cancel/',{'reason':'改期','operation_id':str(uuid.uuid4())})
        self.assertEqual(response.status_code,200,response.content)
        finished.refresh_from_db();pending.refresh_from_db()
        self.assertEqual((finished.status,pending.status),('订单已取消','订单已取消'))
        self.assertTrue(OrderStatusLog.objects.filter(order=order,from_status=Order.STATUS_IN_PROGRESS,
            to_status=Order.STATUS_IN_PROGRESS,reason__contains=f'成员#{finished.pk}（陪玩#{finished.player_id}）取消前已完成').exists())

    def test_paused_partially_completed_public_api_replay_and_finances(self):
        from apps.earnings.models import PlayerWallet
        from apps.orders.cancellation_models import OrderReplacementState
        order_no = self.post('/staff/api/dispatch/orders/', self.dispatch_payload()).json()['order_no']
        order = Order.objects.get(order_no=order_no)
        now = timezone.now()
        Order.objects.filter(pk=order.pk).update(status=Order.STATUS_IN_PROGRESS,
            timer_started_at=now-timedelta(minutes=10), start_time=now-timedelta(minutes=10),
            is_paused=True, last_paused_at=now-timedelta(minutes=2), paused_duration=60)
        members=[]
        for i in range(2):
            player=self.player('inservice-public-'+str(i))
            player.total_orders=1; player.save(update_fields=['total_orders'])
            PlayerWallet.objects.create(player=player,available_balance='19.20',pending_balance='3.50',debt_balance='1.00')
            member=OrderPlayer.objects.create(order=order,player=player,status='已完成' if i==0 else '已接单')
            segment=StaffServiceSegment.objects.create(order=order,member=member,slot_index=i,
                original_member_id=member.pk,started_at=now-timedelta(minutes=10),
                end_seconds=120 if i==0 else None,ended_at=now-timedelta(minutes=7) if i==0 else None)
            members.append((member,segment,player))
        state=OrderReplacementState.objects.create(order=order,mode='public',status='open',missing_slots=1)
        before=self.financial_snapshot()
        url='/staff/api/dispatch/orders/'+order_no+'/cancel/'
        payload={'reason':'客服取消进行中服务','operation_id':str(uuid.uuid4())}
        detail=self.client.get('/staff/api/dispatch/orders/'+order_no+'/')
        self.assertTrue(detail.json()['can_cancel_dispatch'],detail.content)
        response=self.post(url,payload)
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['offline_refund_status'],'unconfirmed')
        order.refresh_from_db()
        self.assertEqual(order.status,Order.STATUS_CANCELLED)
        self.assertEqual(order.duration_minutes,7)
        self.assertFalse(order.is_paused)
        self.assertIsNone(order.last_paused_at)
        self.assertGreaterEqual(order.paused_duration,180)
        self.assertEqual(order.end_time,order.canceled_at)
        for member,segment,player in members:
            member.refresh_from_db();segment.refresh_from_db();player.refresh_from_db()
            self.assertEqual(member.status,'订单已取消')
            self.assertEqual(player.total_orders,0)
        self.assertEqual(members[0][1].end_seconds,120)
        self.assertEqual(members[1][1].end_seconds,420)
        state.refresh_from_db();self.assertEqual(state.status,'resolved')
        self.assertEqual(before,self.financial_snapshot())
        replay=self.post(url,payload)
        self.assertEqual(replay.status_code,200,replay.content)
        self.assertEqual(OrderStatusLog.objects.filter(order=order,to_status=Order.STATUS_CANCELLED).count(),1)
        self.assertEqual(before,self.financial_snapshot())

    def test_inservice_public_permission_and_existing_earning_protection(self):
        from apps.earnings.models import PlayerEarning
        from apps.staff_console.models import StaffAccount
        order_no=self.post('/staff/api/dispatch/orders/',self.dispatch_payload()).json()['order_no']
        order=Order.objects.get(order_no=order_no)
        now=timezone.now()
        Order.objects.filter(pk=order.pk).update(status=Order.STATUS_IN_PROGRESS,timer_started_at=now-timedelta(minutes=3))
        url='/staff/api/dispatch/orders/'+order_no+'/cancel/'
        StaffAccount.objects.filter(user=self.actor).update(permissions=['staff_console.access_console'])
        response=self.post(url,{'reason':'越权取消','operation_id':str(uuid.uuid4())})
        self.assertEqual(response.status_code,403,response.content)
        StaffAccount.objects.filter(user=self.actor).update(permissions=['staff_console.access_console','dispatch.use_console'])
        player=self.player('inservice-earning-player')
        PlayerEarning.objects.create(order=order,player=player,gross_amount=100,commission_rate=25,
            commission_amount=25,net_amount=75,review_until=now)
        before=self.financial_snapshot()
        response=self.post(url,{'reason':'工资保护','operation_id':str(uuid.uuid4())})
        self.assertEqual(response.status_code,409,response.content)
        order.refresh_from_db();self.assertEqual(order.status,Order.STATUS_IN_PROGRESS)
        self.assertEqual(before,self.financial_snapshot())

    def test_inservice_audit_failure_rolls_back_clock_and_segments(self):
        from unittest.mock import patch
        order_no=self.post('/staff/api/dispatch/orders/',self.dispatch_payload()).json()['order_no']
        order=Order.objects.get(order_no=order_no)
        now=timezone.now()
        Order.objects.filter(pk=order.pk).update(status=Order.STATUS_IN_PROGRESS,timer_started_at=now-timedelta(minutes=3))
        player=self.player('inservice-rollback-player')
        member=OrderPlayer.objects.create(order=order,player=player)
        segment=StaffServiceSegment.objects.create(order=order,member=member,slot_index=0,original_member_id=member.pk)
        before=self.financial_snapshot()
        with patch('apps.dispatch.cancellations.OrderStatusLog.objects.create',side_effect=RuntimeError('audit failure')) as fail_audit:
            response=self.post('/staff/api/dispatch/orders/'+order_no+'/cancel/',{'reason':'回滚测试','operation_id':str(uuid.uuid4())})
        self.assertEqual(response.status_code,500,response.content)
        fail_audit.assert_called_once()
        order.refresh_from_db();member.refresh_from_db();segment.refresh_from_db()
        self.assertEqual(order.status,Order.STATUS_IN_PROGRESS)
        self.assertIsNone(order.end_time)
        self.assertIsNone(segment.end_seconds)
        self.assertEqual(member.status,'已接单')
        self.assertEqual(before,self.financial_snapshot())


class InServiceTargetedTests(TestCase):
    setUp = test_cancel_zero_renewal.CancelZeroRenewalTests.setUp
    financial_snapshot = test_cancellations.DispatchCancellationTests.financial_snapshot

    def test_cancel_preserves_completed_targeted_member_history_without_segments(self):
        import json
        now=timezone.now()
        Order.objects.filter(pk=self.root.pk).update(status=Order.STATUS_IN_PROGRESS,timer_started_at=now-timedelta(minutes=3))
        OrderPlayer.all_objects.filter(pk=self.member.pk).update(status='已完成')
        self.assertFalse(StaffServiceSegment.objects.filter(order=self.root).exists())
        payload={'reason':'改期','operation_id':str(uuid.uuid4())}
        response=self.client.post('/staff/api/dispatch/targeted/orders/'+self.root.order_no+'/cancel/',json.dumps(payload),content_type='application/json',HTTP_X_STAFF_ACTOR=str(self.actor.pk))
        self.assertEqual(response.status_code,200,response.content)
        self.member.refresh_from_db();self.assertEqual(self.member.status,'订单已取消')
        self.assertTrue(OrderStatusLog.objects.filter(order=self.root,from_status=Order.STATUS_IN_PROGRESS,
            to_status=Order.STATUS_IN_PROGRESS,reason__contains=f'成员#{self.member.pk}（陪玩#{self.player.pk}）取消前已完成').exists())

    def test_running_targeted_api_refund_obligation_and_replay(self):
        import json
        from apps.dispatch.models import OfflineRefund
        from apps.earnings.models import PlayerWallet
        now=timezone.now()
        Order.objects.filter(pk=self.root.pk).update(status=Order.STATUS_IN_PROGRESS,
            timer_started_at=now-timedelta(minutes=5),start_time=now-timedelta(minutes=5))
        segment=StaffServiceSegment.objects.create(order=self.root,member=self.member,slot_index=0,
            original_member_id=self.member.pk,started_at=now-timedelta(minutes=5))
        PlayerWallet.objects.create(player=self.player,available_balance='21.40',pending_balance='4.00',debt_balance='2.00')
        before=self.financial_snapshot()
        detail=self.client.get('/staff/api/dispatch/orders/'+self.root.order_no+'/')
        self.assertTrue(detail.json()['can_cancel_targeted'],detail.content)
        url='/staff/api/dispatch/targeted/orders/'+self.root.order_no+'/cancel/'
        payload={'reason':'专属进行中取消','operation_id':str(uuid.uuid4())}
        def post():
            return self.client.post(url,json.dumps(payload),content_type='application/json',HTTP_X_STAFF_ACTOR=str(self.actor.pk))
        response=post()
        self.assertEqual(response.status_code,200,response.content)
        self.root.refresh_from_db();self.member.refresh_from_db();segment.refresh_from_db();self.player.refresh_from_db()
        self.assertEqual(self.root.status,Order.STATUS_CANCELLED)
        self.assertEqual(self.root.end_time,self.root.canceled_at)
        self.assertEqual(self.root.duration_minutes,5)
        self.assertGreaterEqual(segment.end_seconds,300)
        self.assertEqual(self.member.status,'订单已取消')
        self.assertEqual(self.player.total_orders,0)
        refund=OfflineRefund.objects.get(order=self.root)
        self.assertEqual((str(refund.amount),refund.status),('50.00','pending'))
        self.assertEqual(before,self.financial_snapshot())
        self.assertEqual(post().status_code,200)
        self.assertEqual(OfflineRefund.objects.filter(order=self.root).count(),1)
        self.assertEqual(OrderStatusLog.objects.filter(order=self.root,to_status=Order.STATUS_CANCELLED).count(),1)
        self.assertEqual(before,self.financial_snapshot())

    def test_inservice_targeted_permission_and_active_renewal_protection(self):
        import json
        from apps.staff_console.models import StaffAccount
        from apps.dispatch.models import OfflineRefund
        now=timezone.now()
        Order.objects.filter(pk=self.root.pk).update(status=Order.STATUS_IN_PROGRESS,timer_started_at=now-timedelta(minutes=3))
        url='/staff/api/dispatch/targeted/orders/'+self.root.order_no+'/cancel/'
        def post():
            payload={'reason':'保护测试','operation_id':str(uuid.uuid4())}
            return self.client.post(url,json.dumps(payload),content_type='application/json',HTTP_X_STAFF_ACTOR=str(self.actor.pk))
        StaffAccount.objects.filter(user=self.actor).update(permissions=['staff_console.access_console'])
        response=post();self.assertEqual(response.status_code,403,response.content)
        StaffAccount.objects.filter(user=self.actor).update(permissions=['staff_console.access_console','dispatch.use_console'])
        Order.objects.filter(pk=self.child.pk).update(status=Order.STATUS_COMPLETED,booked_hours=1,total_amount=50)
        before=self.financial_snapshot()
        response=post();self.assertEqual(response.status_code,400,response.content)
        self.root.refresh_from_db();self.assertEqual(self.root.status,Order.STATUS_IN_PROGRESS)
        self.assertFalse(OfflineRefund.objects.filter(order=self.root).exists())
        self.assertEqual(before,self.financial_snapshot())
