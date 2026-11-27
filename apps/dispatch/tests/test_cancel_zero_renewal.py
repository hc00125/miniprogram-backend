"""Regression for the existing targeted cancel button after renewal -> zero."""
import uuid
from decimal import Decimal
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.exceptions import APIException
from apps.catalog.models import Package, PackageSpec, PlayerType
from apps.players.models import Player, PlayerServiceListing
from apps.orders.models import Order, OrderPlayer, OrderStatusLog
from apps.dispatch.models import Customer, DispatchReceipt, TargetedDispatch, OfflineRefund
from apps.dispatch.targeted_refunds import block_reason, cancel_offline_targeted
from apps.staff_console.models import StaffAccount


class CancelZeroRenewalTests(TestCase):
    def setUp(self):
        self.actor=User.objects.create_user(username='cancel-button-staff')
        StaffAccount.objects.create(user=self.actor,display_name='合成客服',permissions=['staff_console.access_console','dispatch.use_console'])
        self.client.force_login(self.actor)
        kind=PlayerType.objects.create(name='cancel-button-kind',priority=1)
        player_user=User.objects.create_user(username='cancel-button-player')
        self.player=Player.objects.create(user=player_user,name='合成陪玩',player_type=kind,status='approved',is_online=True,total_orders=1)
        package=Package.objects.create(name='合成单人服务',base_price=50,player_count=1)
        spec=PackageSpec.objects.create(package=package,name='合成规格',price=50)
        listing=PlayerServiceListing.objects.create(player=self.player,spec=spec,status='approved',is_available=True)
        customer=Customer.objects.create(nickname='合成老板',created_by=self.actor)
        self.root=Order.objects.create(order_no='20261104000000AB01',source='staff',fulfillment_mode='targeted',customer=customer,created_by=self.actor,package=package,spec_id=spec.pk,target_player=self.player,target_player_name_snapshot=self.player.name,required_players=1,booked_hours=1,total_price_per_hour=50,total_amount=50,paid=True,payment_method='staff_offline',status=Order.STATUS_READY_TO_START)
        self.member=OrderPlayer.objects.create(order=self.root,player=self.player)
        self.receipt=DispatchReceipt.objects.create(order=self.root,request_key=uuid.uuid4(),request_digest='a'*64,received_amount=50,receipt_note='合成原单实收',created_by=self.actor)
        TargetedDispatch.objects.create(order=self.root,listing=listing,snapshot={'player_id':self.player.pk,'spec_id':spec.pk,'total_amount_yuan':'50.00'})
        self.child=Order.objects.create(order_no='20261104000000AB02',parent_order=self.root,order_type=Order.ORDER_TYPE_RENEWAL,source='staff',fulfillment_mode='targeted',customer=customer,created_by=self.actor,package=package,spec_id=spec.pk,target_player=self.player,required_players=1,booked_hours=0,total_amount=0,total_price_per_hour=50,paid=True,payment_method='staff_offline',status=Order.STATUS_CANCELLED,end_time=timezone.now())
        self.child_receipt=DispatchReceipt.objects.create(order=self.child,request_key=uuid.uuid4(),request_digest='b'*64,received_amount=50,receipt_note='保留的合成续单原实收',created_by=self.actor)

    def test_zero_cancelled_renewal_restores_detail_cancel_flag(self):
        response=self.client.get('/staff/api/dispatch/orders/'+self.root.order_no+'/')
        self.assertEqual(response.status_code,200,response.content)
        self.assertTrue(response.json()['can_cancel_targeted'],response.json().get('targeted_cancel_block_reason'))

    def test_cancel_keeps_child_receipt_and_is_idempotent(self):
        refund=cancel_offline_targeted(self.root,'合成取消',self.actor)
        self.root.refresh_from_db();self.child.refresh_from_db();self.child_receipt.refresh_from_db()
        self.assertEqual(self.root.status,Order.STATUS_CANCELLED)
        self.assertEqual((refund.amount,refund.status),(Decimal('50.00'),'pending'))
        self.assertEqual((self.child.status,self.child.booked_hours,self.child.total_amount),(Order.STATUS_CANCELLED,0,0))
        self.assertEqual(self.child_receipt.received_amount,Decimal('50.00'))
        self.assertEqual(cancel_offline_targeted(self.root,'重复请求',self.actor).pk,refund.pk)
        self.assertEqual(OfflineRefund.objects.count(),1)
        self.assertEqual(OrderStatusLog.objects.filter(order=self.root,to_status=Order.STATUS_CANCELLED).count(),1)
        self.player.refresh_from_db();self.assertEqual(self.player.total_orders,0)
        self.assertFalse(OfflineRefund.objects.filter(order=self.child).exists())

    def test_live_renewal_still_blocks(self):
        Order.objects.filter(pk=self.child.pk).update(status=Order.STATUS_COMPLETED,booked_hours=1,total_amount=50)
        self.assertTrue(block_reason(self.root))
        with self.assertRaises(APIException):cancel_offline_targeted(self.root,'合成拒绝',self.actor)
        self.assertFalse(OfflineRefund.objects.exists())

    def test_cancelled_nonzero_renewal_still_blocks(self):
        Order.objects.filter(pk=self.child.pk).update(total_amount=50)
        self.assertTrue(block_reason(self.root))
        with self.assertRaises(APIException):cancel_offline_targeted(self.root,'合成拒绝',self.actor)

    def test_cancelled_nonzero_hours_still_blocks(self):
        Order.objects.filter(pk=self.child.pk).update(booked_hours=1)
        self.assertTrue(block_reason(self.root))

    def test_started_root_still_blocks(self):
        self.root.start_time=timezone.now();self.root.save(update_fields=['start_time'])
        self.assertTrue(block_reason(self.root))
        with self.assertRaises(APIException):cancel_offline_targeted(self.root,'合成拒绝',self.actor)

    def test_root_receipt_mismatch_still_blocks(self):
        DispatchReceipt.objects.filter(pk=self.receipt.pk).update(received_amount=49)
        self.assertTrue(block_reason(self.root))
        with self.assertRaises(APIException):cancel_offline_targeted(self.root,'合成拒绝',self.actor)

    def test_no_renewal_original_cancel_remains_available(self):
        self.child_receipt.delete();self.child.delete()
        self.assertEqual(block_reason(self.root),'')
        refund=cancel_offline_targeted(self.root,'合成原流程',self.actor)
        self.assertEqual(refund.amount,Decimal('50.00'))
