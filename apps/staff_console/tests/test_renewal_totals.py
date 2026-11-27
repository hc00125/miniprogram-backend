"""Cumulative final-hour contract; real Session/CSRF, ORM and PostgreSQL."""
import uuid
from decimal import Decimal
from django.test import TestCase
from apps.orders.models import Order
from apps.dispatch.models import DispatchReceipt
from apps.staff_console.models import Operation
from apps.earnings.models import PlayerEarning, WalletLedger
from .test_renewal_adjustments import AdjustmentFixture


class TotalFixture(AdjustmentFixture):
    def total_path(self, suffix='renewal-total-adjustments/'):
        return '/staff/api/dispatch/orders/'+self.order.order_no+'/'+suffix

    def total_preview(self, hours):
        r=self.post_json(self.total_path('renewal-total-preview/'), {'target_hours':str(hours)})
        self.assertEqual(r.status_code,200,r.content)
        return r.json()

    def total_payload(self, hours):
        q=self.total_preview(hours)
        self.assertTrue(q['can_submit'],q)
        return dict(operation_id=str(uuid.uuid4()),target_hours=str(hours),quote_version=q['quote_version'],
            reason='synthetic cumulative correction',service_unperformed_confirmed=True,refund_unpaid_confirmed=True,
            received=Decimal(q['additional_payment_yuan'])>0,received_amount_yuan=q['additional_payment_yuan'],
            receipt_note='synthetic additional received' if Decimal(q['additional_payment_yuan'])>0 else '')

    def total_adjust(self, hours):
        data=self.total_payload(hours)
        r=self.post_json(self.total_path(),data)
        self.assertEqual(r.status_code,201,r.content)
        return data,r.json()


class RenewalTotalTests(TotalFixture,TestCase):
    def test_parent_receipt_is_immutable_and_later_projection_does_not_rewrite_history(self):
        from django.db import DatabaseError,transaction
        data,result=self.total_adjust(1)
        changed=dict(result,after_hours='9')
        with self.assertRaises(DatabaseError),transaction.atomic():
            Operation.objects.filter(pk=data['operation_id']).update(result=changed,after=changed)
        self.total_adjust(0)
        r=self.client.get(self.total_path()+data['operation_id']+'/')
        self.assertEqual(r.status_code,200,r.content);self.assertEqual(r.json(),result)
        self.assertEqual(self.post_json(self.total_path(),data).json(),result)

    def test_detail_exposes_cumulative_default_without_hiding_existing_history(self):
        r=self.client.get('/staff/api/dispatch/orders/'+self.order.order_no+'/')
        self.assertEqual(r.status_code,200,r.content)
        dto=r.json()
        self.assertIn('renewal_total',dto)
        self.assertEqual((dto['renewal_total']['current_hours'],dto['renewal_total']['root_hours']),('2','2'))
        self.assertTrue(dto['can_adjust_renewal_total'])
        from apps.staff_console.models import StaffAccount
        self.actor.is_superuser=False;self.actor.save(update_fields=['is_superuser'])
        StaffAccount.objects.create(user=self.actor,permissions=['staff_console.access_console','dispatch.use_console'])
        dto=self.client.get('/staff/api/dispatch/orders/'+self.order.order_no+'/').json()
        self.assertFalse(dto['can_adjust_renewal_total'])
        self.assertEqual(len(dto['renewal_adjustment_records']),1)
        self.assertTrue(dto['renewal_total_block_reason'])

    def test_generic_recovery_cannot_bypass_cumulative_permission_or_actor(self):
        data,result=self.total_adjust(1)
        r=self.client.get('/staff/api/operations/'+data['operation_id']+'/')
        self.assertEqual(r.status_code,403,r.content)
        from django.contrib.auth import get_user_model
        other=get_user_model().objects.create_user(username='other-total',is_superuser=True)
        self.client.force_login(other)
        self.assertEqual(self.client.get(self.total_path()+data['operation_id']+'/').status_code,404)
        self.assertEqual(self.client.get('/staff/api/operations/'+data['operation_id']+'/').status_code,403)
        self.client.force_login(self.actor)
        self.assertEqual(self.client.get(self.total_path()+data['operation_id']+'/').json(),result)

    def test_multiple_purchases_shrink_newest_zero_restore_and_extra_hour(self):
        _,second=self.renew()
        before_root=Order.objects.filter(pk=self.order.pk).values().get()
        receipts=list(DispatchReceipt.objects.order_by('pk').values())
        q=self.total_preview(1)
        self.assertEqual([a['target_hours'] for a in q['allocations']],['1','0'])
        data,result=self.total_adjust(1)
        self.child.refresh_from_db();second.refresh_from_db()
        self.assertEqual((self.child.booked_hours,second.booked_hours),(1,0))
        self.assertEqual(result['pending_refund_yuan'],'90.00')
        self.assertEqual(len(result['changes']),2)
        for c in result['changes']:
            op=Operation.objects.get(pk=c['operation_id'])
            self.assertEqual((op.action,op.target_id),('dispatch.adjust_renewal',c['renewal_order_no']))
            self.assertEqual(op.payload['parent_operation_id'],data['operation_id'])
        for hours,expected in [(0,(0,0)),(3,(2,1)),(4,(2,2))]:
            _,r=self.total_adjust(hours)
            self.assertEqual(r['received_additional_yuan'],'0.00')
            self.child.refresh_from_db();second.refresh_from_db()
            self.assertEqual((self.child.booked_hours,second.booked_hours),expected)
        self.assertEqual(list(DispatchReceipt.objects.order_by('pk').values()),receipts)
        self.package.base_price=999;self.package.save(update_fields=['base_price'])
        _,r=self.total_adjust(5)
        self.assertEqual(r['received_additional_yuan'],'30.00')
        self.assertEqual((r['before_renewal_amount_yuan'],r['after_renewal_amount_yuan']),('120.00','150.00'))
        self.assertEqual(self.order.renewal_orders.count(),3)
        self.assertEqual(Order.objects.filter(pk=self.order.pk).values().get(),before_root)
        self.assertEqual(self.client.get(self.total_path()+data['operation_id']+'/').json(),result)
        self.assertEqual(self.post_json(self.total_path(),data).json(),result)
        # A newly purchased hourly child stays compatible with ordinary correction.
        newest=self.order.renewal_orders.order_by('-renewal_index').first()
        self.adjust(0,newest)
        self.assertEqual(self.total_preview(5)['additional_payment_yuan'],'0.00')

    def test_root_two_hours_can_purchase_exactly_one_new_hour(self):
        self.order=self.make_order(2)
        root_before=Order.objects.filter(pk=self.order.pk).values().get()
        q=self.total_preview(1)
        self.assertTrue(q['can_submit'],q)
        self.assertEqual((q['root_hours'],q['current_hours'],q['target_hours']),('2','0','1'))
        self.assertEqual(q['additional_payment_yuan'],'30.00')
        self.assertEqual(q['allocations'][0]['kind'],'new')
        self.assertIsNone(q['allocations'][0]['renewal_order_no'])
        data,result=self.total_adjust(1)
        self.assertEqual((result['before_hours'],result['after_hours'],result['received_additional_yuan']),('0','1','30.00'))
        child=self.order.renewal_orders.get()
        self.assertEqual((child.booked_hours,child.total_amount,child.items.get().quantity),(1,30,1))
        receipt=DispatchReceipt.objects.get(order=child)
        op=Operation.objects.get(pk=receipt.request_key)
        self.assertEqual(op.action,'dispatch.renew_order')
        self.assertEqual(op.payload['pricing_basis'],'frozen-hour-v1')
        self.assertNotIn('units',op.payload)
        self.assertEqual(op.result['added_booked_hours'],'1')
        from apps.staff_console.renewal_adjustments import source
        self.assertEqual(source(child)['original_hours'],1)
        recovered=self.client.get('/staff/api/dispatch/orders/'+self.order.order_no+'/renewals/'+str(op.pk)+'/')
        self.assertEqual(recovered.status_code,200,recovered.content)
        self.assertEqual(recovered.json(),op.result)
        self.assertEqual(self.post_json(self.total_path(),data).json(),result)
        self.assertEqual(self.client.get(self.total_path()+data['operation_id']+'/').json(),result)
        self.assertEqual(Order.objects.filter(pk=self.order.pk).values().get(),root_before)
        self.assertFalse(PlayerEarning.objects.exists());self.assertFalse(WalletLedger.objects.exists())
