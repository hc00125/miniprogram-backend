import uuid
from decimal import Decimal
from datetime import timedelta
from django.test import TestCase
from django.utils import timezone
from apps.dispatch.tests.test_custom import CustomFixture,PREFIX
from apps.orders.models import Order,OrderDesignation
from apps.dispatch.models import OfflineRefund

class CustomAftercareTests(CustomFixture,TestCase):
    def targeted(self):
        ps=[self.player('aftercare-'+str(i)) for i in range(3)]
        order,raw,q,dto=self.created(self.payload(fulfillment_mode='targeted',required_players=3,required_player_types=[],target_player_ids=[p.pk for p in ps]))
        return order,ps
    def test_public_and_targeted_unstarted_cancel_record_manual_refund_without_money_transfer(self):
        from apps.orders.services import grab_order
        from apps.orders.designations import accept_designation
        from apps.payments.models import Payment,Refund
        from apps.wallet.models import ClientWalletLedger
        for mode in ('public','targeted'):
            if mode=='public':order,raw,q,dto=self.created();p=self.player('public-cancel');grab_order(order.order_no,p,p.user)
            else:order,ps=self.targeted();p=ps[0];accept_designation(order.order_no,p,p.user)
            key=str(uuid.uuid4());url='/staff/api/dispatch/orders/'+order.order_no+'/cancel/'
            res=self.post(url,{'operation_id':key,'reason':'客户改期'})
            self.assertEqual(res.status_code,200,res.content)
            self.assertTrue(OfflineRefund.objects.filter(order=order,status='pending').exists())
            refund=OfflineRefund.objects.get(order=order);self.assertEqual(refund.amount,Decimal('100.02'))
            self.assertEqual(res.json()['offline_refund_status'],'pending')
            order.refresh_from_db();self.assertEqual((order.status,order.paid,order.payment_method),(Order.STATUS_CANCELLED,True,'staff_offline'))
            p.refresh_from_db();self.assertEqual(p.total_orders,0)
            self.assertFalse(order.designations.filter(status__in=['pending','accepted']).exists())
            self.assertEqual(order.order_players.get(player=p).status,'订单已取消')
            self.assertFalse(Payment.objects.exists());self.assertFalse(Refund.objects.exists());self.assertFalse(ClientWalletLedger.objects.exists())
            manual='/staff/api/dispatch/targeted/orders/'+order.order_no+'/refund-complete/'
            data={'operation_id':str(uuid.uuid4()),'confirmed':True,'note':'人工核对已通过原线下渠道完成退款'}
            done=self.post(manual,data);self.assertEqual(done.status_code,200,done.content)
            refund.refresh_from_db();self.assertEqual((refund.status,refund.completed_by_id,refund.completion_note),('completed',self.actor.pk,data['note']))
            self.assertEqual(self.post(manual,data).json(),done.json())
            self.assertFalse(ClientWalletLedger.objects.exists())
    def test_public_hourly_native_swap_and_started_cancel_boundary(self):
        from unittest.mock import patch
        from apps.orders.services import grab_order,start_timer,complete_order
        order,raw,q,dto=self.created()
        ps=[self.player('public-roster-'+str(i)) for i in range(2)]
        for p in ps:grab_order(order.order_no,p,p.user)
        start=timezone.now()+timedelta(minutes=1)
        with patch('django.utils.timezone.now',return_value=start):start_timer(order,ps[0],ps[0].user)
        incoming=self.player('public-roster-incoming');outgoing=order.order_players.get(player=ps[0])
        with patch('django.utils.timezone.now',return_value=start+timedelta(seconds=60)):
            response=self.post('/staff/api/operations/orders/'+order.order_no+'/replace/',{'operation_id':str(uuid.uuid4()),'outgoing_member_id':outgoing.pk,'incoming_player_id':incoming.pk,'reason':'按原公开小时名额规则换人'})
        self.assertEqual(response.status_code,200,response.content)
        outgoing.refresh_from_db();self.assertFalse(outgoing.is_active)
        refused=self.post('/staff/api/dispatch/orders/'+order.order_no+'/cancel/',{'operation_id':str(uuid.uuid4()),'reason':'不得取消已服务金额'})
        self.assertEqual(refused.status_code,409,refused.content);self.assertFalse(OfflineRefund.objects.filter(order=order).exists())
        with patch('django.utils.timezone.now',return_value=start+timedelta(seconds=120)):
            for p in (incoming,ps[1]):complete_order(order,p,p.user)
        self.assertEqual(order.player_earnings.count(),3)
        self.assertEqual(sum(e.gross_amount for e in order.player_earnings.all()),Decimal(q['settlement_preview']['gross_fish']))

    def test_maximum_cancel_and_refund_notes_retain_full_authoritative_text(self):
        order,raw,q,dto=self.created()
        reason='取'*200
        response=self.post('/staff/api/dispatch/orders/'+order.order_no+'/cancel/',{'operation_id':str(uuid.uuid4()),'reason':reason})
        self.assertEqual(response.status_code,200,response.content)
        refund=OfflineRefund.objects.get(order=order);self.assertEqual(refund.reason,reason)
        manual='/staff/api/dispatch/targeted/orders/'+order.order_no+'/refund-complete/'
        note='实'*300
        response=self.post(manual,{'operation_id':str(uuid.uuid4()),'confirmed':True,'note':note})
        self.assertEqual(response.status_code,200,response.content)
        refund.refresh_from_db();self.assertEqual(refund.completion_note,note)
        from apps.orders.models import OrderStatusLog
        limit=OrderStatusLog._meta.get_field('reason').max_length
        self.assertTrue(all(len(s.reason or '')<=limit for s in order.status_logs.all()))

    def test_swap_decline_or_expiry_keeps_original_service_and_never_cancels_paid_order(self):
        from apps.orders.designations import accept_designation,decline_designation,expire_due_designations
        order,ps=self.targeted()
        for p in ps:accept_designation(order.order_no,p,p.user)
        order.refresh_from_db();outgoing=order.order_players.get(player=ps[0])
        incoming=self.player('swap-decline')
        def request_swap(player):
            response=self.post('/staff/api/operations/orders/'+order.order_no+'/replace/',{'operation_id':str(uuid.uuid4()),'outgoing_member_id':outgoing.pk,'incoming_player_id':player.pk,'reason':'核实接替邀请'})
            self.assertEqual(response.status_code,200,response.content)
        request_swap(incoming)
        self.assertTrue(order.designations.filter(player=incoming,status='pending').exists())
        from rest_framework.test import APIClient
        client=APIClient();client.force_authenticate(incoming.user)
        invitations=client.get('/api/player/designation-invitations')
        self.assertEqual(invitations.status_code,200,invitations.content)
        self.assertTrue(any(r['order_no']==order.order_no for r in invitations.json()))
        decline_designation(order.order_no,incoming,incoming.user)
        order.refresh_from_db();self.assertEqual(order.status,Order.STATUS_READY_TO_START)
        self.assertEqual(order.order_players.count(),3);self.assertFalse(OfflineRefund.objects.filter(order=order).exists())
        expiry=self.player('swap-expiry');request_swap(expiry)
        order.designations.filter(player=expiry).update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(expire_due_designations(order=order),1)
        self.assertEqual(order.designations.get(player=expiry).status,'expired')
        order.refresh_from_db();self.assertEqual(order.status,Order.STATUS_READY_TO_START)
        self.assertFalse(order.staff_roster_changes.exists());self.assertTrue(order.order_players.filter(pk=outgoing.pk).exists())

    def test_targeted_hourly_swap_invites_new_person_and_settles_trusted_segments(self):
        from unittest.mock import patch
        from rest_framework.test import APIClient
        from apps.orders.designations import accept_designation
        from apps.orders.services import start_timer,complete_order
        from apps.orders.models import OrderPlayer
        order,ps=self.targeted()
        for p in ps:accept_designation(order.order_no,p,p.user)
        order.refresh_from_db()
        start=timezone.now()+timedelta(minutes=1)
        with patch('django.utils.timezone.now',return_value=start): start_timer(order,ps[0],ps[0].user)
        outgoing=order.order_players.get(player=ps[0]);incoming=self.player('swap-incoming')
        key=str(uuid.uuid4());url='/staff/api/operations/orders/'+order.order_no+'/replace/'
        with patch('django.utils.timezone.now',return_value=start+timedelta(seconds=30)):
            res=self.post(url,{'operation_id':key,'outgoing_member_id':outgoing.pk,'incoming_player_id':incoming.pk,'reason':'客户与人员已核实换人'})
        self.assertEqual(res.status_code,200,res.content)
        self.assertTrue(res.json()['data']['pending_acceptance'])
        self.assertTrue(order.order_players.filter(pk=outgoing.pk).exists())
        self.assertFalse(order.order_players.filter(player=incoming).exists())
        self.assertTrue(order.designations.filter(player=incoming,status='pending').exists())
        pc=APIClient();pc.force_authenticate(incoming.user)
        with patch('django.utils.timezone.now',return_value=start+timedelta(seconds=60)):
            accepted=pc.post('/api/player/order/'+order.order_no+'/designation/accept',{},format='json')
        self.assertEqual(accepted.status_code,200,accepted.content)
        outgoing.refresh_from_db();self.assertFalse(outgoing.is_active)
        self.assertEqual(order.order_players.count(),3)
        self.assertTrue(OrderPlayer.all_objects.filter(pk=outgoing.pk).exists())
        self.assertEqual(order.staff_roster_changes.count(),1)
        self.assertEqual(order.designations.get(player=ps[0]).status,'cancelled')
        with patch('django.utils.timezone.now',return_value=start+timedelta(seconds=120)):
            for p in [incoming]+ps[1:]:complete_order(order,p,p.user)
        order.refresh_from_db();self.assertEqual(order.status,Order.STATUS_COMPLETED)
        earnings=list(order.player_earnings.order_by('player_id'))
        self.assertEqual(len(earnings),4)
        self.assertEqual(sum(e.gross_amount for e in earnings),Decimal('1000.20'))
        self.assertEqual(order.player_earnings.get(player=incoming).gross_amount,order.player_earnings.get(player=ps[0]).gross_amount)
        self.assertTrue(all(e.commission_rate==Decimal('0.00') for e in earnings))
        self.assertEqual(len(order.staff_custom_snapshot['target_player_ids']),3)

    def test_targeted_decline_and_expiry_cancel_entire_roster_never_public(self):
        from apps.orders.designations import accept_designation,decline_designation,expire_due_designations
        order,ps=self.targeted();accept_designation(order.order_no,ps[0],ps[0].user)
        decline_designation(order.order_no,ps[1],ps[1].user)
        order.refresh_from_db();self.assertEqual((order.status,order.fulfillment_mode),(Order.STATUS_CANCELLED,'targeted'))
        self.assertTrue(OfflineRefund.objects.filter(order=order,status='pending').exists())
        self.assertEqual(order.designations.get(player=ps[1]).status,'declined')
        self.assertFalse(order.designations.filter(status__in=['accepted','pending']).exists())
        self.assertEqual(order.staff_custom_snapshot['target_player_ids'],[p.pk for p in ps])
        # Separate real order; preserve declined and accepted history above.
        ps2=[self.player('expiry-'+str(i)) for i in range(3)]
        second,raw,q,dto=self.created(self.payload(fulfillment_mode='targeted',required_players=3,required_player_types=[],target_player_ids=[p.pk for p in ps2]))
        second.designations.update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(expire_due_designations(order=second),3)
        second.refresh_from_db();self.assertEqual(second.status,Order.STATUS_CANCELLED)
        self.assertTrue(OfflineRefund.objects.filter(order=second,status='pending').exists())
        self.assertEqual(expire_due_designations(order=second),0)
