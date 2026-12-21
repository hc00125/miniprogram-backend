"""Cumulative financial safeguards and rollback, entirely synthetic PostgreSQL."""
import json
import re
import uuid
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from apps.orders.models import Order,OrderItem,OrderPlayer,OrderStatusLog
from apps.orders.services import grab_order,start_timer,complete_order
from apps.players.models import Player
from apps.dispatch.models import DispatchReceipt
from apps.staff_console.models import Operation,StaffAccount,RenewalPurchase,RenewalAdjustment
from apps.earnings.models import PlayerEarning,PlayerWallet,WalletLedger
from .test_renewal_totals import TotalFixture


class RenewalTotalSafety(TotalFixture,TestCase):
    def state(self):
        from apps.payments.models import Payment,Refund
        return {m.__name__:list(m.objects.order_by('pk').values()) for m in (Order,OrderItem,OrderPlayer,OrderStatusLog,
            Operation,RenewalPurchase,RenewalAdjustment,DispatchReceipt,PlayerEarning,PlayerWallet,WalletLedger,Payment,Refund)}

    def finish(self,players=None):
        t0=timezone.now()-timedelta(hours=1)
        with patch('django.utils.timezone.now',return_value=t0):self.order=start_timer(self.order,self.player,self.actor)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(minutes=10)):
            for p in players or [self.player]:complete_order(self.order,p,self.actor)
        self.order.refresh_from_db()

    def multi(self):
        self.package.player_count=2;self.package.base_price=30.01;self.package.save()
        self.player=Player.objects.create(name='total-cent-first',player_type=self.kind,status='approved',is_online=True)
        self.order=self.make_order(2)
        second=Player.objects.create(name='total-cent-second',player_type=self.kind,status='approved',is_online=True)
        self.order=grab_order(self.order.order_no,second)
        self.creation,self.child=self.renew();self.renew()
        self.finish([self.player,second])

    def test_multi_child_pending_wages_apply_once_per_person_and_preserve_identity(self):
        self.multi()
        before=list(PlayerEarning.objects.filter(order=self.order).order_by('pk').values())
        root=Order.objects.filter(pk=self.order.pk).values().get()
        self.assertEqual([str(e['net_amount']) for e in before],['756.25','756.25'])
        q=self.total_preview(1)
        self.assertEqual([r['after_net_fish'] for r in q['wage_changes']],['378.13','378.13'])
        self.assertEqual([(r.get('before_gross_fish'),r.get('after_gross_fish'),r.get('commission_rate'),r.get('before_commission_fish'),r.get('after_commission_fish')) for r in q['wage_changes']],
            [('900.30','450.15','16.00','144.05','72.02')]*2)
        _,r=self.total_adjust(1)
        after=list(PlayerEarning.objects.filter(order=self.order).order_by('pk').values())
        for old,new,row in zip(before,after,r['wage_changes']):
            self.assertEqual((new['id'],new['review_until'],new['status']),(old['id'],old['review_until'],'pending'))
            self.assertEqual(new['net_amount'],Decimal('378.13'))
            ledger=WalletLedger.objects.get(entry_type='earning_adjusted',reference_id=new['id'])
            self.assertEqual(ledger.delta,Decimal('-378.12'))
        self.assertEqual(Order.objects.filter(pk=self.order.pk).values().get(),root)
        for hours in (0,4,5,0,5):self.total_adjust(hours)
        self.assertEqual(PlayerEarning.objects.filter(order=self.order).count(),2)
        self.assertEqual([str(e.net_amount) for e in PlayerEarning.objects.filter(order=self.order).order_by('pk')],['882.29','882.29'])

    def test_final_outer_audit_later_event_new_receipt_and_second_ledger_fail_atomically(self):
        self.multi()
        for model,target in ((Operation,1),(RenewalAdjustment,2),(WalletLedger,2)):
            data=self.total_payload(0);before=self.state();original=model.save;seen=[]
            def fail(obj,*args,**kwargs):
                result=original(obj,*args,**kwargs)
                relevant=(model is Operation and obj.action=='dispatch.adjust_renewal_total' and obj.status=='succeeded') or (
                    model is RenewalAdjustment) or (model is WalletLedger and obj.entry_type=='earning_adjusted')
                if relevant:
                    seen.append(obj.pk)
                    if len(seen)==target:raise RuntimeError('synthetic cumulative later real-write failure')
                return result
            with patch.object(model,'save',fail):r=self.post_json(self.total_path(),data)
            self.assertEqual(r.status_code,500,(model,r.content));self.assertEqual(len(seen),target)
            self.assertEqual(self.state(),before)
            self.assertEqual(self.client.get(self.total_path()+data['operation_id']+'/').status_code,404)
        # New purchase receipt index fails after the real INSERT.
        data=self.total_payload(5);before=self.state();original=DispatchReceipt.save
        def fail_receipt(obj,*a,**kw):
            result=original(obj,*a,**kw);raise RuntimeError('synthetic cumulative receipt write failed')
        with patch.object(DispatchReceipt,'save',fail_receipt):r=self.post_json(self.total_path(),data)
        self.assertEqual(r.status_code,500,r.content);self.assertEqual(self.state(),before)

    def test_same_target_completed_pending_does_not_rewrite_earnings_or_ledger(self):
        self.finish();data=self.total_payload(2);before=self.state()
        r=self.post_json(self.total_path(),data)
        self.assertEqual(r.status_code,200,r.content);self.assertTrue(r.json()['no_change'])
        after=self.state();self.assertEqual(len(after.pop('Operation')),len(before.pop('Operation'))+1)
        self.assertEqual(after,before)

    def test_same_target_new_key_no_financial_dml_old_key_later_and_payload_conflict(self):
        data,old=self.total_adjust(1)
        before=self.state();noop=self.total_payload(1)
        r=self.post_json(self.total_path(),noop)
        self.assertEqual(r.status_code,200,r.content);self.assertTrue(r.json()['no_change']);self.assertEqual(r.json()['changes'],[])
        after=self.state();self.assertEqual(len(after.pop('Operation')),len(before.pop('Operation'))+1);self.assertEqual(after,before)
        self.total_adjust(0)
        with CaptureQueriesContext(connection) as queries:r=self.post_json(self.total_path(),data)
        self.assertEqual(r.json(),old)
        self.assertFalse(any(re.search(r'^\s*(INSERT|UPDATE|DELETE)\b',q['sql'],re.I) for q in queries.captured_queries))
        self.assertEqual(self.post_json(self.total_path(),dict(data,reason='another intent')).status_code,409)

    def test_exact_fields_amount_confirmations_actor_uuid_csrf_and_main_resolver(self):
        from django.urls import resolve
        from apps.staff_console import renewal_total_views as v
        for path,view in ((self.total_path('renewal-total-preview/'),v.total_preview),(self.total_path(),v.total_adjustment),
                (self.total_path()+str(uuid.uuid4())+'/',v.total_recover)):
            self.assertIs(resolve(path,urlconf='config.urls').func,view)
        data=self.total_payload(3)
        for amount in ('0.00','30','030.00','30.0','-30.00','NaN',30,True,None):
            self.assertEqual(self.post_json(self.total_path(),dict(data,received_amount_yuan=amount)).status_code,400,amount)
        for field in ('service_unperformed_confirmed','refund_unpaid_confirmed','received'):
            for value in (False,None,'true',1):
                self.assertEqual(self.post_json(self.total_path(),dict(data,**{field:value})).status_code,400,(field,value))
        for target in (1,True,None,'01','-1','1.0','1e1','NaN',' 1'):
            self.assertEqual(self.post_json(self.total_path('renewal-total-preview/'),{'target_hours':target}).status_code,400,target)
        self.assertEqual(self.post_json(self.total_path(),dict(data,operation_id=data['operation_id'].upper())).status_code,400)
        self.assertEqual(self.post_json(self.total_path(),dict(data,units=1)).status_code,400)
        self.assertEqual(self.client.post(self.total_path(),json.dumps(data),content_type='application/json').status_code,403)
        self.assertEqual(self.client.post(self.total_path(),json.dumps(data),content_type='application/json',HTTP_X_CSRFTOKEN=self.client.cookies['csrftoken'].value).status_code,400)
        self.assertEqual(self.client.post(self.total_path(),json.dumps(data),content_type='application/json',HTTP_X_CSRFTOKEN=self.client.cookies['csrftoken'].value,HTTP_X_STAFF_ACTOR='999999').status_code,409)
        self.assertFalse(Operation.objects.filter(pk=data['operation_id']).exists())

    def test_preview_is_pure_and_authorization_applies_to_replay_and_recovery(self):
        with CaptureQueriesContext(connection) as queries:q=self.total_preview(0)
        self.assertTrue(q['can_submit'],q)
        self.assertFalse(any(re.search(r'^\s*(INSERT|UPDATE|DELETE)\b',q['sql'],re.I) for q in queries.captured_queries))
        data,r=self.total_adjust(1)
        self.actor.is_superuser=False;self.actor.save(update_fields=['is_superuser'])
        perms=['staff_console.access_console','dispatch.use_console','staff_console.adjust_renewals']
        account=StaffAccount.objects.create(user=self.actor,permissions=perms)
        for permission in perms:
            StaffAccount.objects.filter(pk=account.pk).update(permissions=[p for p in perms if p!=permission])
            self.assertEqual(self.post_json(self.total_path('renewal-total-preview/'),{'target_hours':'0'}).status_code,403)
            self.assertEqual(self.post_json(self.total_path(),data).status_code,403)
            self.assertEqual(self.client.get(self.total_path()+data['operation_id']+'/').status_code,403)
        StaffAccount.objects.filter(pk=account.pk).update(permissions=perms)
        self.assertEqual(self.client.get(self.total_path()+data['operation_id']+'/').json(),r)

    def test_overtime_purchase_scopes_parent_confirmation_to_existing_renewal_changes(self):
        prior=Operation.objects.get(pk=self.creation['operation_id'])
        prior_payload=prior.payload.copy()
        t0=timezone.now()-timedelta(hours=5)
        with patch('django.utils.timezone.now',return_value=t0):self.order=start_timer(self.order,self.player,self.actor)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(hours=4,seconds=1)):
            q=self.total_preview(3)
            self.assertTrue(q['can_submit'],q)
            self.assertEqual([a['kind'] for a in q['allocations']],['unchanged','new'])
            data,result=self.total_adjust(3)
            parent=Operation.objects.get(pk=data['operation_id'])
            self.assertTrue(parent.payload['service_unperformed_confirmed'])
            self.assertEqual(parent.payload['service_unperformed_confirmation_scope'],
                'existing_renewal_allocation_changes_only_excludes_new_purchases')
            self.assertEqual(result['received_additional_yuan'],'30.00')
            child=Operation.objects.get(pk=result['changes'][0]['operation_id'])
            self.assertEqual(child.action,'dispatch.renew_order')
            self.assertNotIn('service_unperformed_confirmed',child.payload)
            self.assertEqual(self.post_json(self.total_path(),data).json(),result)
            self.assertEqual(Operation.objects.get(pk=prior.pk).payload,prior_payload)

    def test_legacy_parent_replay_preserves_original_payload_and_digest(self):
        from apps.staff_console import renewal_totals
        original_commit=renewal_totals.commit
        def legacy_commit(root_no,data,actor,operation):
            outcome=original_commit(root_no,data,actor,operation)
            operation.payload.pop('service_unperformed_confirmation_scope')
            return outcome
        with patch.object(renewal_totals,'commit',side_effect=legacy_commit):
            data,result=self.total_adjust(1)
        old=Operation.objects.get(pk=data['operation_id'])
        old_payload,old_digest=old.payload.copy(),old.request_digest
        self.assertNotIn('service_unperformed_confirmation_scope',old_payload)
        response=self.post_json(self.total_path(),data)
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json(),result)
        old.refresh_from_db()
        self.assertEqual((old.payload,old.request_digest),(old_payload,old_digest))

    def test_real_service_prefix_checks_shrink_and_early_restore_not_only_total(self):
        _,second=self.renew()
        t0=timezone.now()-timedelta(hours=5)
        with patch('django.utils.timezone.now',return_value=t0):self.order=start_timer(self.order,self.player,self.actor)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(hours=2,minutes=30)):
            self.adjust(1)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(hours=3,minutes=30)):
            # Current chain is root2 + early1 + later2; restoring early
            # would steal already performed later service even though total grows.
            q=self.total_preview(4)
            self.assertFalse(q['can_submit']);self.assertEqual(q['block_code'],'service_already_performed')
            self.assertFalse(self.total_preview(1)['can_submit'])
            self.assertTrue(self.total_preview(2)['can_submit'])

    def test_clock_boundary_and_version_drift_are_rechecked_after_preview(self):
        t0=timezone.now()-timedelta(hours=1)
        with patch('django.utils.timezone.now',return_value=t0):self.order=start_timer(self.order,self.player,self.actor)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=1)):data=self.total_payload(0)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=2)):
            self.assertEqual(data['quote_version'],self.total_preview(0)['quote_version'])
        with patch('django.utils.timezone.now',return_value=t0+timedelta(hours=2,seconds=1)):
            r=self.post_json(self.total_path(),data)
        self.assertEqual(r.status_code,409,r.content);self.assertEqual(r.json()['code'],'service_already_performed')
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=3)):
            data=self.total_payload(1);self.adjust(0)
            self.assertEqual(self.post_json(self.total_path(),data).status_code,409)

    def test_refunds_unknown_sources_roster_and_nonpending_money_never_overridden(self):
        from apps.payments.models import Payment,Refund
        for model,query,change in ((Order,dict(pk=self.child.pk),dict(status=Order.STATUS_CANCELLED)),
                (DispatchReceipt,dict(order=self.child),dict(request_key=uuid.uuid4())),
                (OrderPlayer,dict(order=self.child),dict(commission_rate_snapshot=99))):
            with transaction.atomic():
                model.objects.filter(**query).update(**change)
                self.assertFalse(self.total_preview(0)['can_submit']);transaction.set_rollback(True)
        with transaction.atomic():
            p=Payment(order=self.child,payment_no='total-synthetic',channel='wechat',amount=60);Payment.objects.bulk_create([p])
            Refund.objects.bulk_create([Refund(payment=p,order=self.child,refund_no='total-synthetic',amount=1,status='succeeded')])
            q=self.total_preview(3);self.assertFalse(q['can_submit']);self.assertEqual(q['block_code'],'refund_unknown')
            transaction.set_rollback(True)
        self.finish();e=PlayerEarning.objects.get(order=self.order)
        for change in ({'status':'available'},{'withdrawing_amount':1},{'withdrawn_amount':1},{'freeze_reason':'review'}, {'net_amount':1}):
            with transaction.atomic():
                PlayerEarning.objects.filter(pk=e.pk).update(**change)
                self.assertFalse(self.total_preview(0)['can_submit']);transaction.set_rollback(True)

    def test_maximum_operator_reason_and_receipt_note_reach_real_pg_without_truncation(self):
        data=self.total_payload(0);data['reason']='合成说明'*500
        r=self.post_json(self.total_path(),data)
        self.assertEqual(r.status_code,201,r.content)
        self.assertEqual(Operation.objects.get(pk=data['operation_id']).reason,data['reason'])
        self.assertTrue(all(len(x.reason)<=200 for x in OrderStatusLog.objects.all()))
        extra=self.total_payload(3);extra['receipt_note']='合'*200
        r=self.post_json(self.total_path(),extra);self.assertEqual(r.status_code,201,r.content)
        receipt=DispatchReceipt.objects.get(pk=r.json()['changes'][-1]['receipt_id'])
        self.assertEqual(receipt.receipt_note,extra['receipt_note'])
        bad=dict(extra,operation_id=str(uuid.uuid4()),receipt_note='合'*201)
        self.assertEqual(self.post_json(self.total_path(),bad).status_code,400)
        bad=dict(extra,operation_id=str(uuid.uuid4()),reason='合'*2001)
        self.assertEqual(self.post_json(self.total_path(),bad).status_code,400)

    def test_preview_rejects_new_purchase_that_native_old_earning_columns_cannot_hold(self):
        self.package.base_price=1000;self.package.save(update_fields=['base_price'])
        self.order=self.make_order(2)
        q=self.total_preview(2000000)
        self.assertFalse(q['can_submit'],q)
        self.assertEqual(q['block_code'],'wage_amount_exceeded')

    def test_hourly_single_correction_handles_missing_or_multiple_root_items_as_blocked(self):
        self.order=self.make_order(2);_,result=self.total_adjust(1)
        child=self.order.renewal_orders.get()
        item=self.order.items.get()
        with transaction.atomic():
            item.pk=None;item.save()
            q=self.preview(0,child)
            self.assertFalse(q['can_submit']);self.assertEqual(q['block_code'],'unsupported_source')
            transaction.set_rollback(True)
        with transaction.atomic():
            self.order.items.all().delete()
            q=self.preview(0,child)
            self.assertFalse(q['can_submit']);self.assertEqual(q['block_code'],'unsupported_source')
            transaction.set_rollback(True)

    def test_preview_never_signs_new_duration_that_integer_projection_cannot_store(self):
        self.order=self.make_order(2)
        q=self.total_preview(100000000)
        self.assertFalse(q['can_submit'],q)
        self.assertEqual(q['block_code'],'renewal_duration_exceeded')

    def test_new_purchase_rejects_noncent_hourly_amount_with_clear_reason(self):
        self.order=self.make_order(3)
        Order.objects.filter(pk=self.order.pk).update(total_amount=10)
        OrderItem.objects.filter(order=self.order).update(quantity=1,unit_price=10,amount=10)
        DispatchReceipt.objects.filter(order=self.order).update(received_amount=10)
        q=self.total_preview(1);self.assertFalse(q['can_submit']);self.assertTrue(q['block_reason'])
