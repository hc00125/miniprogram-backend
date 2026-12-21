"""Immutable custom purchase decoder shared by renewal and offline aftercare."""
import copy
from decimal import Decimal
from apps.common.money import money
from apps.staff_console.http import ConsoleError

def fail(message):
    raise ConsoleError('custom_purchase_conflict',message,409)

def original_purchase(order,item=None,receipt=None,hourly=False):
    from apps.dispatch.models import DispatchReceipt
    from apps.staff_console.models import Operation
    from .services import digest
    snap=order.staff_custom_snapshot
    receipt=receipt or DispatchReceipt.objects.filter(order=order).first()
    op=Operation.objects.filter(pk=receipt.request_key).first() if receipt else None
    items=list(order.items.all()) if item is None else [item]
    if not isinstance(snap,dict) or snap.get('schema_version')!='staff-custom-v1' or len(items)!=1 or not op:
        fail('缺少完整定制购买、正式明细、原操作或线下实收证据')
    item=items[0];p=op.payload;a=op.after;r=op.result
    if (op.status!='succeeded' or op.action!='dispatch.create_custom' or op.actor_id!=order.created_by_id
            or op.actor_id!=receipt.created_by_id or op.target_type!='dispatch_custom_submission'
            or op.target_id!=str(receipt.request_key) or str(op.pk)!=snap.get('request_key')
            or snap.get('actor_id')!=op.actor_id or a.get('purchase')!=snap
            or a.get('order_no')!=order.order_no or a.get('receipt_id')!=receipt.pk
            or r.get('request_payload')!=p or r.get('request_key')!=str(op.pk) or r.get('operation_id')!=str(op.pk)
            or r.get('order_no')!=order.order_no or r.get('quote_version')!=snap.get('quote_version')
            or p.get('quote_version')!=snap.get('quote_version') or p.get('received') is not True
            or p.get('receipt_note')!=receipt.receipt_note or digest(p)!=receipt.request_digest
            or order.source!='staff' or order.payment_method!='staff_offline' or not order.paid
            or order.payment_confirmed_by_id!=receipt.created_by_id
            or order.package.selling_mode!='staff_custom_internal' or order.is_custom):
        fail('定制合同、创建审计与原收款身份不一致')
    for field in ('service_name','service_content','game_service_id','group_id','product_type','fulfillment_mode','required_players','required_player_types','target_player_ids','requires_escort_qualification','billing_unit','hours','game_id','template_package_id','template_spec_id'):
        if p.get(field)!=snap.get(field):fail('定制合同与原请求内容不一致')
    if (Decimal(p.get('unit_price_yuan'))!=Decimal(snap['unit_price_yuan']) or Decimal(p.get('commission_rate'))!=Decimal(snap['commission_rate'])
            or order.required_players!=snap['required_players'] or order.fulfillment_mode!=snap['fulfillment_mode']
            or order.package.group_id!=snap['group_id'] or order.package.product_type!=snap['product_type']
            or order.commission_policy!='product-spec-v1' or order.commission_rate_snapshot!=Decimal(snap['commission_rate'])):
        fail('定制购买量价、履约或冻结费率投影发生漂移')
    expected_sources=([dict(package_id=order.package_id,spec_id=None,rate=snap['commission_rate'],player_id=pk,type_id=None) for pk in snap['target_player_ids']] if snap['fulfillment_mode']=='targeted' else [dict(package_id=order.package_id,spec_id=None,rate=snap['commission_rate'],player_id=None,type_id=row['type_id']) for row in snap['required_player_types'] for _ in range(row['count'])])
    if order.commission_sources_snapshot!=expected_sources or order.designated_types!=snap['qualification_snapshot']:
        fail('购买名额抽成或冻结资格投影与不可变原合同不一致')
    amount=money(snap['total_amount_yuan']);unit=money(snap['unit_price_yuan'])
    quantity=snap['hours'] if snap['billing_unit']=='hour' else 1
    if (type(quantity) is not int or quantity<=0 or unit*quantity!=amount or receipt.received_amount!=amount
            or money(order.total_amount)!=amount or money(order.total_price_per_hour)!=unit
            or money(item.amount)!=amount or money(item.unit_price)!=unit or item.quantity!=quantity
            or item.package_id!=order.package_id or item.spec_id is not None
            or item.package_name!=snap['service_name'] or item.description!=snap['service_content']
            or order.package_name_snapshot!=snap['service_name']):
        fail('定制原购金额、原单价、正式明细或实收发生漂移')
    if hourly:
        if snap['billing_unit']!='hour':raise ConsoleError('per_order_not_hourly','保底按单不适用小时续单或累计调整',409)
        if Decimal(str(order.booked_hours))!=quantity:fail('当前时长与不可变原购小时数不一致')
    return dict(contract='audited-staff-custom-hourly-v1' if hourly else 'audited-staff-custom-purchase-v1',hours=snap['hours'],receipt_id=receipt.pk,request_digest=receipt.request_digest,request=p,operation_id=str(op.pk),operation_digest=op.request_digest,original_snapshot=snap)

def renewal_snapshot(root,hours,amount,operation):
    if not root.staff_custom_snapshot:return {}
    if root.staff_custom_snapshot['billing_unit']!='hour':
        raise ConsoleError('per_order_not_hourly','保底按单不适用小时续单',409)
    snap=copy.deepcopy(root.staff_custom_snapshot)
    snap.update(hours=int(hours),total_amount_yuan=format(money(amount),'.2f'),request_key=str(operation.pk),actor_id=operation.actor_id,
        quote_version=operation.payload.get('quote_version') or operation.request_digest,root_order_no=root.order_no,
        root_request_key=root.staff_custom_snapshot['request_key'],purchase_kind='renewal')
    return snap
