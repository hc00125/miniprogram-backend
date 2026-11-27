"""Custom hourly compatibility at the shipped renewal endpoints."""
import copy
import uuid
from decimal import Decimal
from django.test import TestCase
from apps.dispatch.tests.test_custom import CustomFixture, PREFIX
from apps.orders.models import Order
from apps.dispatch.models import DispatchReceipt

class CustomRenewalTests(CustomFixture,TestCase):
    def lineup(self,mode='public',count=2,**kwargs):
        from apps.orders.services import grab_order
        from apps.orders.designations import accept_designation
        ps=[self.player('renew-%s-%s'%(mode,i)) for i in range(count)]
        data=self.payload(fulfillment_mode=mode,required_players=count,required_player_types=[{'type_id':self.kind.pk,'count':count}] if mode=='public' else [],target_player_ids=[p.pk for p in ps] if mode=='targeted' else [],hours=3,unit_price_yuan='10.01',commission_rate='16.00')
        data.update(kwargs)
        root,raw,q,dto=self.created(data)
        for p in ps:
            (grab_order if mode=='public' else accept_designation)(root.order_no,p,p.user)
        root.refresh_from_db()
        return root,ps,raw
    def total(self,root,target):
        url='/staff/api/dispatch/orders/'+root.order_no+'/'
        q=self.post(url+'renewal-total-preview/',{'target_hours':str(target)})
        self.assertEqual(q.status_code,200,q.content);q=q.json();self.assertTrue(q['can_submit'],q)
        amount=q['additional_payment_yuan']
        data=dict(operation_id=str(uuid.uuid4()),target_hours=str(target),quote_version=q['quote_version'],reason='合成累计调整',service_unperformed_confirmed=True,refund_unpaid_confirmed=True,received=amount!='0.00',received_amount_yuan=amount,receipt_note='核实补购线下实收' if amount!='0.00' else '')
        result=self.post(url+'renewal-total-adjustments/',data)
        self.assertIn(result.status_code,(200,201),result.content)
        self.assertEqual(self.post(url+'renewal-total-adjustments/',data).json(),result.json())
        return result.json()
    def test_per_order_renewal_is_explicitly_inapplicable_and_hour_projection_drift_is_rejected(self):
        from apps.orders.services import grab_order
        order,raw,q,dto=self.created(self.payload(product_type='guarantee',billing_unit='order',hours=None,required_players=1,required_player_types=[{'type_id':self.kind.pk,'count':1}]))
        p=self.player('guarantee-renew-boundary');grab_order(order.order_no,p,p.user)
        response=self.post('/staff/api/dispatch/orders/'+order.order_no+'/renewal-quote/',{'units':1})
        self.assertEqual(response.status_code,409,response.content);self.assertIn('按单',response.json()['detail'])
        preview=self.post('/staff/api/dispatch/orders/'+order.order_no+'/renewal-total-preview/',{'target_hours':'1'})
        self.assertFalse(preview.json()['can_submit']);self.assertIn('按单',preview.json()['block_reason'])
        root,ps,request=self.lineup('public')
        Order.objects.filter(pk=root.pk).update(booked_hours=4)
        response=self.post('/staff/api/dispatch/orders/'+root.order_no+'/renewal-quote/',{'units':1})
        self.assertEqual(response.status_code,409,response.content)
        self.assertEqual(root.staff_custom_snapshot['hours'],3)
        self.assertFalse(root.renewal_orders.exists())

    def test_hourly_renewal_rejects_mutated_commission_sources_against_immutable_purchase(self):
        root,ps,raw=self.lineup('public')
        from apps.orders.models import Order
        broken=copy.deepcopy(root.commission_sources_snapshot);broken[0]['rate']='100.00'
        Order.objects.filter(pk=root.pk).update(commission_sources_snapshot=broken)
        response=self.post('/staff/api/dispatch/orders/'+root.order_no+'/renewal-quote/',{'units':1})
        self.assertEqual(response.status_code,409,response.content)
        self.assertFalse(root.renewal_orders.exists())

    def test_units_renewal_freezes_own_purchase_and_single_adjustment_preserves_receipt(self):
        root,ps,raw=self.lineup('public')
        url='/staff/api/dispatch/orders/'+root.order_no+'/'
        q=self.post(url+'renewal-quote/',{'units':2});self.assertEqual(q.status_code,200,q.content);q=q.json()
        data=dict(operation_id=str(uuid.uuid4()),units=2,quote_version=q['quote_version'],received=True,received_amount_yuan=q['total_amount_yuan'],receipt_note='核实两份原购收款')
        res=self.post(url+'renewals/',data);self.assertEqual(res.status_code,201,res.content)
        child=root.renewal_orders.get();self.assertEqual(child.staff_custom_snapshot.get('hours'),6)
        self.assertEqual(child.staff_custom_snapshot['total_amount_yuan'],'60.06')
        self.assertEqual(child.staff_custom_snapshot['unit_price_yuan'],'10.01')
        child_url='/staff/api/dispatch/renewals/'+child.order_no+'/'
        preview=self.post(child_url+'duration-preview/',{'target_hours':'1'});self.assertEqual(preview.status_code,200,preview.content);preview=preview.json();self.assertTrue(preview['can_submit'],preview)
        change=dict(operation_id=str(uuid.uuid4()),target_hours='1',quote_version=preview['quote_version'],reason='仅纠正单笔未服务区间',service_unperformed_confirmed=True,refund_unpaid_confirmed=True)
        result=self.post(child_url+'duration-adjustments/',change);self.assertEqual(result.status_code,201,result.content)
        child.refresh_from_db();self.assertEqual((child.booked_hours,child.total_amount),(1,10.01))
        self.assertEqual(child.staff_custom_snapshot['hours'],6)
        self.assertEqual(child.dispatch_receipt.received_amount,Decimal('60.06'))
        self.assertEqual(self.client.get(url+'renewals/'+data['operation_id']+'/').json()['added_booked_hours'],'6')

    def test_public_and_targeted_hourly_cumulative_shrink_restore_and_extra_purchase(self):
        from apps.orders.services import start_timer,complete_order
        for mode in ('public','targeted'):
            root,players,raw=self.lineup(mode)
            frozen=copy.deepcopy(root.staff_custom_snapshot)
            first=self.total(root,1)
            child=root.renewal_orders.get()
            self.assertEqual((child.booked_hours,child.total_amount),(1,10.01))
            self.assertEqual((child.staff_custom_snapshot['hours'],child.staff_custom_snapshot['total_amount_yuan']),(1,'10.01'))
            receipt=DispatchReceipt.objects.get(order=child);self.assertEqual(receipt.received_amount,Decimal('10.01'))
            self.total(root,0);child.refresh_from_db();self.assertEqual((child.booked_hours,child.total_amount,child.status),(0,0,Order.STATUS_CANCELLED))
            self.total(root,1);child.refresh_from_db();self.assertEqual(child.status,Order.STATUS_COMPLETED)
            extra=self.total(root,4);self.assertEqual(extra['received_additional_yuan'],'30.03')
            self.assertEqual(root.renewal_orders.count(),2)
            self.assertEqual(sum(Decimal(str(c.total_amount)) for c in root.renewal_orders.all()),Decimal('40.04'))
            root.refresh_from_db();self.assertEqual(root.staff_custom_snapshot,frozen);self.assertEqual((root.booked_hours,root.total_amount,root.timer_started_at),(3,30.03,None))
            start_timer(root,players[0],players[0].user)
            for p in players:complete_order(root,p,p.user)
            self.assertEqual(sum(e.gross_amount for e in root.player_earnings.all()),Decimal('700.70'))
            self.assertEqual(root.player_earnings.count(),2)
            self.assertEqual(self.client.get(PREFIX+'submissions/'+raw['request_key']+'/').json()['request_payload'],raw)
