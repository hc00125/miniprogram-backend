"""Synthetic cross-release integration: custom order with shipped aftercare."""
import uuid
from datetime import timedelta
from unittest.mock import patch
from django.test import TestCase
from django.utils import timezone
from apps.dispatch.tests.test_custom import CustomFixture
from apps.dispatch.tests.test_custom_renewals import CustomRenewalTests
from apps.dispatch.models import OfflineRefund, DispatchReceipt
from apps.orders.models import Order
from apps.orders.services import start_timer

class CustomForwardTests(CustomFixture, TestCase):
    lineup=CustomRenewalTests.lineup
    total=CustomRenewalTests.total

    def test_overtime_custom_public_and_targeted_can_purchase_and_replay(self):
        for mode in ('public','targeted'):
            root,players,_=self.lineup(mode, count=1)
            t0=timezone.now()-timedelta(hours=5)
            with patch('django.utils.timezone.now',return_value=t0):
                start_timer(root,players[0],players[0].user)
            with patch('django.utils.timezone.now',return_value=t0+timedelta(hours=4)):
                result=self.total(root,1)
            self.assertEqual(result['received_additional_yuan'],'10.01')
            child=root.renewal_orders.get()
            self.assertEqual(child.staff_custom_snapshot['unit_price_yuan'],'10.01')
            self.assertEqual(str(DispatchReceipt.objects.get(order=child).received_amount),'10.01')
            self.assertEqual(root.renewal_orders.count(),1)

    def test_started_custom_public_and_targeted_cancel_retains_receipt_and_no_wage(self):
        for mode in ('public','targeted'):
            root,players,_=self.lineup(mode,count=1)
            start_timer(root,players[0],players[0].user)
            url='/staff/api/dispatch/orders/'+root.order_no+'/cancel/'
            payload={'operation_id':str(uuid.uuid4()),'reason':'合成取消进行中订单'}
            result=self.post(url,payload)
            self.assertEqual(result.status_code,200,result.content)
            self.assertEqual(self.post(url,payload).json(),result.json())
            root.refresh_from_db()
            self.assertEqual((root.status,root.paid,root.payment_method),(Order.STATUS_CANCELLED,True,'staff_offline'))
            self.assertEqual(OfflineRefund.objects.filter(order=root,status='pending').count(),1)
            self.assertTrue(DispatchReceipt.objects.filter(order=root).exists())
            self.assertFalse(root.player_earnings.exists())
