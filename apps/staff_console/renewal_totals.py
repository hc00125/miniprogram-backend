"""Final cumulative renewal hours, with real per-purchase audit operations.

The outer operation owns the whole transaction. Each new purchase has its own
renew_order operation and receipt; each projection change has its own ordinary
adjust_renewal operation/event. Existing PostgreSQL guards remain authoritative.
"""
import json
import uuid
from decimal import Decimal
from django.db.models import Max, Q
from django.utils import timezone
from django.utils.crypto import salted_hmac
from apps.dispatch.models import DispatchReceipt
from apps.orders.models import Order, OrderItem, OrderPlayer, OrderStatusLog
from apps.orders.renewals import generate_renewal_order_no
from .http import ConsoleError
from . import renewal_adjustments as single

ZERO=Decimal('0.00')
ACTION='dispatch.adjust_renewal_total'
BASIS='frozen-hour-v1'


def find_root(order_no):
    root=Order.objects.filter(order_no=order_no).first()
    if root is None:
        raise ConsoleError('not_found','原单不存在',404)
    if root.order_type!='normal' or root.parent_order_id:
        raise ConsoleError('invalid_root','累计续单时长必须选择原单',400)
    return root


def root_hour_purchase(root, item, receipt):
    """Verify the shipped hourly creation fingerprint, never today's catalogue.

    Item quantity is only a candidate witness. The original receipt digest must
    match the entire reconstructed request, including the old frozen quote.
    Other historical contracts/missing inputs are unsupported, not guessed.
    """
    if root.staff_custom_snapshot:
        from apps.dispatch.custom_purchase import original_purchase
        return original_purchase(root,item,receipt,hourly=True)
    from itertools import product
    from apps.dispatch.services import digest
    from apps.wallet.spend_service import digest as checkout_digest
    from apps.orders.surcharges import quote_amount
    hours=item.quantity
    if (not 1<=hours<=24 or root.commission_policy!='product-spec-v1'
            or receipt.created_by_id!=root.created_by_id
            or root.payment_confirmed_by_id!=receipt.created_by_id):
        single.fail('unsupported_source','缺少可核对的原固定小时商品购买来源')
    amount=single.money(item.amount)
    from .models import Operation
    operation=Operation.objects.filter(pk=receipt.request_key).first()
    if root.fulfillment_mode==Order.FULFILLMENT_MODE_TARGETED:
        from apps.dispatch.models import TargetedDispatch
        detail=TargetedDispatch.objects.filter(order=root).first()
        if not operation or not detail:
            single.fail('unsupported_source','缺少原指定小时商品创建操作与购买快照')
        p,a,r=operation.payload,operation.after,operation.result
        snapshot=a.get('snapshot') if isinstance(a,dict) else None
        request=snapshot.get('request') if isinstance(snapshot,dict) else None
        if (not all(isinstance(value,dict) for value in (p,a,r,request))
                or operation.status!='succeeded' or operation.action!='dispatch.create_targeted'
                or operation.target_type!='dispatch_submission' or operation.target_id!=str(receipt.request_key)
                or operation.actor_id!=receipt.created_by_id or snapshot!=detail.snapshot
                or p.get('request_key')!=str(receipt.request_key) or p.get('received') is not True
                or type(p.get('hours')) is not int or p['hours']!=hours or digest(p)!=receipt.request_digest
                or p.get('receipt_note')!=receipt.receipt_note
                or any(p.get(key)!=request.get(key) for key in ('customer_ref','listing_id','hours','game_id','boss_note'))
                or snapshot.get('actor_id')!=receipt.created_by_id or request.get('listing_id')!=detail.listing_id
                or (snapshot.get('package_id'),snapshot.get('spec_id'),snapshot.get('player_id'))!=(item.package_id,item.spec_id,root.target_player_id)
                or single.money(snapshot.get('unit_price_yuan'))!=single.money(item.unit_price)
                or single.money(snapshot.get('total_amount_yuan'))!=amount
                or a.get('order_no')!=root.order_no or a.get('receipt_id')!=receipt.pk
                or a.get('operation_id')!=str(operation.pk) or r.get('operation_id')!=str(operation.pk)
                or not isinstance(r.get('body'),dict) or r['body'].get('order_no')!=root.order_no):
            single.fail('source_drift','原指定小时购买、创建操作与收款证据矛盾')
        return dict(contract='audited-targeted-hourly-request-v1',hours=p['hours'],receipt_id=receipt.pk,
            request_digest=receipt.request_digest,request=p,operation_id=str(operation.pk),
            operation_digest=operation.request_digest,original_snapshot=snapshot)
    if root.fulfillment_mode!=Order.FULFILLMENT_MODE_PUBLIC:
        single.fail('unsupported_source','无法证明该履约来源的原购买小时数')
    if operation is not None:
        p,a,r=operation.payload,operation.after,operation.result
        if (not all(isinstance(value,dict) for value in (p,a,r))
                or operation.status!='succeeded' or operation.action!='dispatch.create_order'
                or operation.target_type!='dispatch_submission' or operation.target_id!=str(receipt.request_key)
                or operation.actor_id!=receipt.created_by_id
                or p.get('request_key')!=str(receipt.request_key) or p.get('received') is not True
                or type(p.get('hours')) is not int or p['hours']!=hours
                or (p.get('package_id'),p.get('spec_id'))!=(item.package_id,item.spec_id)
                or p.get('receipt_note')!=receipt.receipt_note or digest(p)!=receipt.request_digest
                or a.get('order_id')!=root.pk or a.get('order_no')!=root.order_no
                or a.get('created_by')!=root.created_by_id or a.get('receipt_id')!=receipt.pk
                or a.get('receipt_created_by')!=receipt.created_by_id
                or a.get('receipt_note')!=receipt.receipt_note or a.get('payment_method')!='staff_offline'
                or single.money(a.get('received_amount'))!=amount
                or r.get('operation_id')!=str(operation.pk) or not isinstance(r.get('body'),dict)
                or r['body'].get('order_no')!=root.order_no):
            single.fail('source_drift','原创建操作、小时商品与收款证据矛盾，不能重新冻结')
        return dict(contract='audited-hourly-dispatch-request-v1',hours=p['hours'],receipt_id=receipt.pk,
            request_digest=receipt.request_digest,request=p,operation_id=str(operation.pk),
            operation_digest=operation.request_digest)
    quote=dict(contract_version='surcharge-v2',base_amount_yuan=single.text(amount),
        surcharge_amount_yuan='0.00',total_amount_yuan=single.text(amount),
        base_amount_diamonds=format(amount*10,'.1f'),total_amount_diamonds=format(amount*10,'.1f'),
        required_players=root.required_players,surcharge=quote_amount(0,root.required_players))
    catalog=checkout_digest(dict(quote=quote,items=[dict(package=item.package_id,spec=item.spec_id,
        quantity=1,unit_price=single.text(single.money(item.unit_price)))],addons=[],addon_id=None,
        booked_hours=str(float(hours))))
    # New legacy HTTP purchases bind the ordinary preview as well as the old
    # checkout quote. Reconstruct only from the saved purchase; neither current
    # catalogue fields nor editable booked_hours can replace the receipt proof.
    purchase=None
    sources=root.commission_sources_snapshot
    if (isinstance(sources,list) and len(sources)==root.required_players and sources
            and all(isinstance(s,dict) and s.get('package_id')==item.package_id
                and s.get('spec_id')==item.spec_id and s.get('player_id') is None for s in sources)):
        from decimal import InvalidOperation
        from apps.dispatch.commission_preview import purchase_preview
        try:
            purchase=purchase_preview(root.package_name_snapshot,root.spec_name_snapshot or '',amount,sources)
        except (InvalidOperation,KeyError,TypeError,ValueError):
            pass  # No valid new preimage; the complete old digest still decides.
    refs=['customer:'+str(root.customer_id)]
    if root.boss_user_id:refs.append('user:'+str(root.boss_user_id))
    notes={'',root.boss_note or ''}
    prefix='预订时长：'+str(hours)+'小时'
    if (root.boss_note or '').startswith(prefix+'\n'):
        notes.add(root.boss_note[len(prefix)+1:])
    if root.boss_note==prefix:notes.add('')
    # Older internal calls omit optional keys; HTTP serializers supply blanks.
    # These are candidate preimages only: none is evidence without digest equality.
    for ref,note,with_spec,with_game,with_note in product(refs,sorted(notes),(False,True),(False,True),(False,True)):
        request=dict(customer_ref=ref,package_id=item.package_id,hours=hours,received=True,
            receipt_note=receipt.receipt_note,request_key=str(receipt.request_key))
        if with_spec:request['spec_id']=item.spec_id
        if with_game:request['game_id']=root.game_id or ''
        if with_note:request['boss_note']=note
        version=dict(catalog=catalog,customer_ref=ref,
            game_id=request.get('game_id',''),boss_note=request.get('boss_note',''))
        versions=[version]
        if purchase is not None:
            versions.append(dict(version,purchase=purchase,commission_sources=sources))
        for version in versions:
            request['quote_version']=digest(version)
            if digest(request)==receipt.request_digest:
                return dict(contract='verified-hourly-dispatch-request-v1',hours=hours,
                    receipt_id=receipt.pk,request_digest=receipt.request_digest,request=request)
    single.fail('unsupported_source','无法用原商品购买快照核对原创建小时请求与收款摘要；不能使用当前时长或新目录价补证')


def frozen_root(root):
    """Prove the original purchase, not the current catalogue or per_hour field."""
    from apps.payments.models import Payment, Refund
    from apps.orders.cancellation_models import OrderReplacementState, PlayerCancellationRecord
    from apps.earnings.models import OrderCommissionOverride
    single.check_customer_readonly(root)
    if root.source!='staff' or root.payment_method!='staff_offline' or not root.paid:
        single.fail('ineligible_root','仅支持原始已收款的客服普通订单')
    single.elapsed_seconds(root)
    receipt=DispatchReceipt.objects.filter(order=root).first()
    amount=single.money(root.total_amount)
    hours=single.decimal(root.booked_hours)
    if hours<=0 or hours!=hours.to_integral_value():
        single.fail('unrepresentable_hours','原单冻结购买时长必须能按整小时精确核对')
    if not receipt or receipt.received_amount!=amount or amount<=0:
        single.fail('source_drift','原单实收与冻结购买金额不一致')
    items=list(root.items.all())
    if len(items)!=1:
        single.fail('unsupported_source','仅支持单一固定商品')
    item=items[0]
    purchase=root_hour_purchase(root,item,receipt)
    if hours!=purchase['hours']:
        single.fail('source_drift','当前原单时长与已证明的原购买小时数不一致，请人工核对')
    hours=Decimal(purchase['hours'])
    rate=amount/hours
    if (single.money(item.amount)!=amount or item.quantity<=0
            or single.money(item.unit_price)*item.quantity!=amount
            or rate!=single.money(rate) or (item.package_id,item.spec_id)!=(root.package_id,root.spec_id)
            or root.pricing_mode!=Order.PRICING_MODE_LEGACY or root.is_custom):
        single.fail('unrepresentable_hours','原单冻结价格不能按整小时精确到分计价，不能取整或读取新目录价')
    family=Q(order=root)|Q(order__parent_order=root)
    if Refund.objects.filter(family).exists():
        single.fail('refund_unknown','存在退款记录，实际已退或状态不明不能自动恢复')
    if Payment.objects.filter(family).exists() or root.surcharge_guarded or root.surcharges.exists():
        single.fail('unsupported_finance','混合支付或加价订单请人工核对')
    if (root.staff_roster_changes.exists() or OrderReplacementState.objects.filter(order=root).exists()
            or PlayerCancellationRecord.objects.filter(order=root).exists()):
        single.fail('unsupported_roster','换人、退出或补位历史订单请人工核对')
    if OrderCommissionOverride.objects.filter(order=root).exists():
        single.fail('unsupported_commission','人工改抽成订单请人工核对')
    members=list(OrderPlayer.all_objects.filter(order=root).order_by('id'))
    expected='已完成' if root.status==Order.STATUS_COMPLETED else '已接单'
    if len(members)!=root.required_players or not members or any(not m.is_active or m.status!=expected for m in members):
        single.fail('unsupported_roster','原阵容不完整、部分完成或历史成员不一致')
    sources=root.commission_sources_snapshot
    if (root.commission_policy not in ('product-spec-v1','standard25-mini16-v1')
            or root.commission_rate_snapshot is None or not isinstance(sources,list)
            or any(m.commission_rate_snapshot!=root.commission_rate_snapshot for m in members)):
        single.fail('unsupported_commission','缺少可相互核对的冻结抽成证据')
    if sources:
        if (len(sources)!=len(members) or any(not isinstance(r,dict) or r.get('kind')=='revenue'
                or r.get('package_id')!=root.package_id or r.get('spec_id')!=root.spec_id
                or single.decimal(r.get('rate'))!=root.commission_rate_snapshot for r in sources)
                or sorted(m.commission_source_index for m in members if m.commission_source_index is not None)!=list(range(len(members)))
                or any(sources[m.commission_source_index].get('player_id') not in (None,m.player_id) for m in members)):
            single.fail('unsupported_commission','混合购买来源、名额或抽成不一致')
    if not 0<=root.commission_rate_snapshot<=100:
        single.fail('unsupported_commission','冻结抽成范围异常')
    return dict(hours=int(hours),hourly_amount=rate,item=item,members=members,receipt=receipt,
        snapshot=dict(hour_purchase=purchase,root=single.fields(root,single.FIXED+('booked_hours','total_amount','pricing_mode','is_custom')),
            item=single.fields(item,single.ITEM),members=[single.fields(m,single.MEMBER+('status',)) for m in members],
            receipt=single.fields(receipt,('id','request_key','request_digest','received_amount','created_by_id','receipt_note'))))


def build_preview(root,target,actor):
    single.check_customer_readonly(root)
    dto=dict(actor_id=actor.pk,root_order_no=root.order_no,target_hours=str(target),current_hours=None,
        root_hours=None,current_renewal_amount_yuan=None,target_renewal_amount_yuan=None,
        recorded_received_amount_yuan=None,pending_refund_before_yuan=None,pending_refund_after_yuan=None,
        pending_refund_delta_yuan=None,amount_delta_yuan=None,additional_payment_yuan=None,
        wage_changes=[],allocations=[],can_submit=False,block_code='',block_reason='',quote_version='',hours_min='0',hours_step='1')
    state=None
    try:
        basis=frozen_root(root)
        rows=[]
        for child in root.renewal_orders.order_by('renewal_index','id'):
            child._state.fields_cache['parent_order']=root
            s=single.source(child)
            if s['hourly_amount']!=basis['hourly_amount']:
                single.fail('mixed_price_source','续单与原单冻结小时价格不一致')
            rows.append(dict(child=child,source=s,target=s['current']))
        current=sum(r['source']['current'] for r in rows)
        current_amount=sum((r['source']['amount'] for r in rows),ZERO)
        received=sum((r['source']['original_amount'] for r in rows),ZERO)
        delta=target-current
        if delta<0:
            remaining=-delta
            for row in reversed(rows):
                cut=min(remaining,row['target']);row['target']-=cut;remaining-=cut
        else:
            remaining=delta
            for row in rows:
                restore=min(remaining,row['source']['original_hours']-row['target'])
                row['target']+=restore;remaining-=restore
        new_hours=remaining if delta>=0 else 0
        new_amount=basis['hourly_amount']*new_hours
        target_amount=basis['hourly_amount']*target
        if new_amount>Decimal('9999999999.99'):
            single.fail('renewal_amount_exceeded','新增收款超过回执金额上限9999999999.99')
        if new_hours*60>2147483647:
            single.fail('renewal_duration_exceeded','新增小时数超出原续单分钟字段可保存范围，请减少目标时长')
        before_prefix=after_prefix=Decimal(basis['hours'])
        elapsed=single.elapsed_seconds(root)
        for row in rows:
            s=row['source'];h=row['target']
            if h!=s['current']:
                boundary=(min(before_prefix,after_prefix)+min(s['current'],h))*3600
                row['service_proof']=dict(elapsed_seconds=str(elapsed),boundary_seconds=str(boundary),
                    elapsed_gate_applied=False,
                    before_prefix_hours=str(before_prefix),after_prefix_hours=str(after_prefix),
                    cutoff=root.end_time.isoformat() if root.end_time else None)
            before_prefix+=s['current'];after_prefix+=h
        # Retain timer evidence for audit, without restricting staff-confirmed
        # renewal corrections by the elapsed service prefix.
        allocations=[dict(renewal_order_no=r['child'].order_no,renewal_index=r['child'].renewal_index,
            original_hours=str(r['source']['original_hours']),current_hours=str(r['source']['current']),target_hours=str(r['target']),
            original_amount_yuan=single.text(r['source']['original_amount']),current_amount_yuan=single.text(r['source']['amount']),
            target_amount_yuan=single.text(basis['hourly_amount']*r['target']),version=r['source']['version'],
            kind='shrink' if r['target']<r['source']['current'] else 'restore' if r['target']>r['source']['current'] else 'unchanged') for r in rows]
        if new_hours:
            allocations.append(dict(renewal_order_no=None,renewal_index=None,original_hours=str(new_hours),current_hours='0',target_hours=str(new_hours),
                original_amount_yuan=single.text(new_amount),current_amount_yuan='0.00',target_amount_yuan=single.text(new_amount),version=0,kind='new'))
        state=dict(basis=basis,rows=rows,new_hours=new_hours,new_amount=new_amount,amount=current_amount,members=basis['members'])
        from .renewal_wages import checked_wages
        wages=checked_wages(root,state,single.money(root.total_amount)+current_amount,target_amount)
        from django.conf import settings
        from apps.earnings.models import PlayerEarning,PlayerWallet
        from apps.earnings.settlements import split_money,get_commission_rate
        from apps.earnings.wallet import qmoney
        field=PlayerEarning._meta.get_field('gross_amount')
        ceiling=Decimal(10)**(field.max_digits-field.decimal_places)-Decimal('0.01')
        gross=split_money(qmoney((single.money(root.total_amount)+target_amount)*Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE))),len(wages))
        before_gross=split_money(qmoney((single.money(root.total_amount)+current_amount)*Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE))),len(wages))
        capacity=[]
        for g,old_g,w,member in zip(gross,before_gross,wages,basis['members']):
            commission_rate=get_commission_rate(root,member)
            w.update(before_gross_fish=single.text(old_g),after_gross_fish=single.text(g),commission_rate=single.text(commission_rate),
                before_commission_fish=single.text(qmoney(old_g*commission_rate/100)),
                after_commission_fish=single.text(qmoney(g*commission_rate/100)))
            wallet=PlayerWallet.objects.filter(player_id=w['player_id']).first()
            pending=wallet.pending_balance if wallet else ZERO
            projected=pending+Decimal(w['delta_net_fish'] if w['applied_to_pending'] else w['after_net_fish'])
            if g>ceiling or projected>ceiling:
                single.fail('wage_amount_exceeded','目标购买对应工资或审核中钱包余额超出原计薪字段精度上限，请减少时长')
            capacity.append([w['player_id'],wallet.pk if wallet else None,single.text(pending)])
        dto.update(current_hours=str(current),root_hours=str(basis['hours']),current_renewal_amount_yuan=single.text(current_amount),
            target_renewal_amount_yuan=single.text(target_amount),recorded_received_amount_yuan=single.text(received),
            pending_refund_before_yuan=single.text(received-current_amount),
            pending_refund_after_yuan=single.text(received+new_amount-target_amount),
            pending_refund_delta_yuan=single.text(current_amount+new_amount-target_amount),
            amount_delta_yuan=single.text(target_amount-current_amount),additional_payment_yuan=single.text(new_amount),
            allocations=allocations,wage_changes=wages,can_submit=True)
        signed=dict(dto=dto,basis=basis['snapshot'],sources=[r['source']['snapshot'] for r in rows],wages=state['wage_quote'],capacity=capacity,
            timer=single.fields(root,('status','start_time','timer_started_at','end_time','paused_duration','last_paused_at','is_paused')))
        dto['quote_version']=salted_hmac('renewal-total-hours-v1',json.dumps(single.normalized(signed),sort_keys=True,separators=(',',':')),algorithm='sha256').hexdigest()
    except ConsoleError as exc:
        if exc.status!=409:raise
        dto.update(can_submit=False,block_code=exc.code,block_reason=exc.message,wage_changes=[])
    return dto,state


def detail_fields(root,actor):
    from .permissions import has_permission
    dto=None;reason='没有调整续单时长权限'
    if has_permission(actor,'staff_console.adjust_renewals'):
        try:
            current=sum((single.decimal(c.booked_hours) for c in root.renewal_orders.filter(paid=True,status=Order.STATUS_COMPLETED)),Decimal('0'))
            if current!=current.to_integral_value():single.fail('unrepresentable_hours','当前续单时长不是整小时')
            dto,_=build_preview(root,int(current),actor)
            reason=dto['block_reason']
        except ConsoleError as exc:
            reason=exc.message
    return dict(renewal_total=dto,can_adjust_renewal_total=bool(dto and dto['can_submit']),renewal_total_block_reason=reason)


def create_hourly(root,hours,amount,basis,data,actor,operation):
    copy=('boss_user_id','customer_id','boss_wechat','game_id','package_id','spec_id','package_name_snapshot','spec_name_snapshot',
        'spec_price_snapshot','required_players','designated_types','designated_players','fulfillment_mode','target_player_id','target_player_name_snapshot',
        'pricing_mode','composition_sku_id','composition_key','composition_virtual_spec_id','composition_price_per_hour','is_custom','custom_price',
        'kook_room_number','kook_room_updated_at','kook_room_updated_by_id')
    now=timezone.now();index=(root.renewal_orders.aggregate(n=Max('renewal_index'))['n'] or 0)+1
    from apps.dispatch.custom_purchase import renewal_snapshot
    child=Order.objects.create(staff_custom_snapshot=renewal_snapshot(root,hours,amount,operation),**{f:getattr(root,f) for f in copy},order_no=generate_renewal_order_no(),source='staff',created_by=actor,
        order_type='renewal',parent_order=root,renewal_index=index,boss_note='原单 '+root.order_no+' 按冻结小时补购',
        total_price_per_hour=float(basis['hourly_amount']),total_amount=float(amount),booked_hours=hours,paid=True,status=Order.STATUS_COMPLETED,
        payment_method='staff_offline',payment_confirmed_at=now,payment_confirmed_by=actor,end_time=now,duration_minutes=hours*60)
    item=basis['item']
    OrderItem.objects.create(order=child,**{f:getattr(item,f) for f in ('package_id','spec_id','package_name','spec_name','spec_display_name','image_url','description','sort_order')},
        unit_price=float(basis['hourly_amount']),quantity=hours,amount=float(amount))
    for member in basis['members']:
        copied=OrderPlayer.objects.create(order=child,player_id=member.player_id,is_designated=member.is_designated,
            designated_type_id=member.designated_type_id,status='已完成',room_join_status=OrderPlayer.ROOM_ENTRY_WAIVED)
        OrderPlayer.objects.filter(pk=copied.pk).update(room_join_deadline=None)
    receipt=DispatchReceipt.objects.create(order=child,request_key=operation.pk,request_digest=operation.request_digest,
        received_amount=amount,receipt_note=data['receipt_note'],created_by=actor)
    result=dict(actor_id=actor.pk,operation_id=str(operation.pk),order_no=root.order_no,renewal_order_no=child.order_no,
        renewal_index=index,received_amount_yuan=single.text(amount),added_booked_hours=str(hours),receipt_id=receipt.pk,status='succeeded',
        pricing_basis=BASIS,parent_operation_id=data['parent_operation_id'])
    before=dict(pricing_basis=BASIS,hourly_amount_yuan=single.text(basis['hourly_amount']),added_booked_hours=str(hours),
        total_amount_yuan=single.text(amount),basis=basis['snapshot'])
    for order in (root,child):
        OrderStatusLog.objects.create(order=order,from_status=order.status,to_status=order.status,operator=actor,
            reason=('累计续单按小时补购 '+child.order_no+'；实收¥'+single.text(amount)+'；原计时不变')[:200])
    return dict(before=before,after=result,result=result)


def write_projection(root,row,wages,data,actor,operation):
    from django.db import connection
    from .models import RenewalPurchase,RenewalAdjustment
    s=row['source'];child=row['child'];target=row['target']
    amount=s['hourly_amount']*target
    pending=s['original_amount']-amount
    purchase=s['purchase'] or RenewalPurchase.objects.create(order=child,root=root,original_operation=s['operation'],receipt=s['receipt'],
        original_hours=s['original_hours'],original_amount=s['original_amount'],received_amount=s['original_amount'],snapshot=s['snapshot'])
    with connection.cursor() as c:
        c.execute('SELECT txid_current()');txid=c.fetchone()[0]
    proof=dict(row['service_proof'],parent_operation_id=operation.payload['parent_operation_id'],wage_scope='aggregate-once')
    event=RenewalAdjustment.objects.create(purchase=purchase,operation=operation,version=s['version']+1,
        before_hours=s['current'],after_hours=target,before_amount=s['amount'],after_amount=amount,pending_refund=pending,
        wage_changes=wages,service_proof=proof,transaction_id=txid)
    status=Order.STATUS_COMPLETED if target else Order.STATUS_CANCELLED
    Order.objects.filter(pk=child.pk).update(booked_hours=target,total_amount=amount,status=status)
    OrderItem.objects.filter(pk=s['item'].pk).update(quantity=s['hourly_quantity']*target,amount=amount)
    for order in (root,child):
        OrderStatusLog.objects.create(order=order,from_status=order.status,to_status=status if order.pk==child.pk else root.status,operator=actor,
            reason=('累计续单调整 '+child.order_no+' '+str(s['current'])+'→'+str(target)+'小时；待线下退款¥'+single.text(pending)+'；'+data['reason'])[:200])
    result=dict(actor_id=actor.pk,operation_id=str(operation.pk),root_order_no=root.order_no,renewal_order_no=child.order_no,
        status='succeeded',no_change=False,adjustment_version=event.version,before_hours=str(s['current']),after_hours=str(target),
        before_amount_yuan=single.text(s['amount']),after_amount_yuan=single.text(amount),original_received_amount_yuan=single.text(s['original_amount']),
        pending_refund_yuan=single.text(pending),refund_status='pending' if pending else 'none',wage_changes=wages,adjustment_id=event.pk,
        parent_operation_id=operation.payload['parent_operation_id'],completed_at=timezone.now().isoformat())
    return dict(before=dict(source=s['snapshot'],before_hours=str(s['current']),version=s['version']),after=result,result=result)


def commit(root_no,data,actor,operation):
    # UUID/opening/actor/customer are already reserved by the outer audit.
    root=Order.objects.select_for_update(nowait=True).get(order_no=root_no)
    identity=getattr(actor,'_renewal_identity',None)
    if not identity or (root.pk,root.customer_id,root.boss_user_id)!=(identity['root_id'],identity['customer_id'],identity['boss_user_id']):
        single.fail('identity_changed','原单老板关联已变化')
    family=[root.pk]+list(root.renewal_orders.values_list('pk',flat=True))
    list(Order.objects.select_for_update(nowait=True).filter(pk__in=family).order_by('pk'))
    list(OrderItem.objects.select_for_update(nowait=True).filter(order_id__in=family).order_by('pk'))
    list(OrderPlayer.all_objects.select_for_update(nowait=True).filter(order_id__in=family).order_by('pk'))
    list(DispatchReceipt.objects.select_for_update(no_key=True,nowait=True).filter(order_id__in=family).order_by('pk'))
    from .models import RenewalPurchase
    from apps.earnings.models import PlayerEarning,PlayerWallet,WithdrawalAllocation
    from apps.players.models import Player
    list(RenewalPurchase.objects.select_for_update(nowait=True).filter(order_id__in=family).order_by('pk'))
    earnings=list(PlayerEarning.objects.select_for_update(nowait=True).filter(order_id__in=family).order_by('pk'))
    players=list(OrderPlayer.all_objects.filter(order=root).values_list('player_id',flat=True))
    list(Player.objects.select_for_update(no_key=True,nowait=True).filter(pk__in=players).order_by('pk'))
    list(PlayerWallet.objects.select_for_update(nowait=True).filter(player_id__in=players).order_by('pk'))
    list(WithdrawalAllocation.objects.select_for_update(nowait=True).filter(earning_id__in=[e.pk for e in earnings]).order_by('pk'))
    target=single.hours_input(data['target_hours']);dto,state=build_preview(root,target,actor)
    if not dto['can_submit']:single.fail(dto['block_code'],dto['block_reason'])
    if data['quote_version']!=dto['quote_version']:single.fail('quote_changed','报价或版本已变化，请保留原请求并重新核实')
    payment=dto['additional_payment_yuan']
    if data['received_amount_yuan']!=payment or data['received']!=(Decimal(payment)>0):
        raise ConsoleError('receipt_mismatch','实收必须等于本次新增购买应补金额',400)
    # Keep the legacy request/SQL marker for old UUID recovery. It is no longer
    # an attestation that service was unperformed: elapsed time does not gate
    # staff-confirmed renewal corrections.
    operation.payload['service_unperformed_confirmation_scope'] = (
        'not_applicable_elapsed_gate_removed')
    from .audit import execute_operation
    changes=[]
    for row in state['rows']:
        s=row['source'];hours=row['target'];child=row['child']
        if hours==s['current']:continue
        key=uuid.uuid5(operation.pk,'projection:'+child.order_no)
        payload=dict(target_hours=str(hours),service_unperformed_confirmed=True,refund_unpaid_confirmed=True,
            parent_operation_id=str(operation.pk),reason=data['reason'])
        op,_=execute_operation(actor=actor,operation_id=key,action='dispatch.adjust_renewal',target_type='order',target_id=child.order_no,
            payload=payload,reason=data['reason'],order_no=root_no,nonblocking_uuid=True,
            callback=lambda op,row=row:write_projection(root,row,dto['wage_changes'],data,op.actor,op))
        changes.append(dict(kind='shrink' if hours<s['current'] else 'restore',operation_id=str(op.pk),renewal_order_no=child.order_no,
            adjustment_id=op.result['adjustment_id'],adjustment_version=op.result['adjustment_version'],
            before_hours=str(s['current']),after_hours=str(hours),after_amount_yuan=op.result['after_amount_yuan']))
    if state['new_hours']:
        key=uuid.uuid5(operation.pk,'hourly-purchase')
        payload=dict(pricing_basis=BASIS,hours=str(state['new_hours']),received=True,received_amount_yuan=payment,
            receipt_note=data['receipt_note'],parent_operation_id=str(operation.pk))
        op,_=execute_operation(actor=actor,operation_id=key,action='dispatch.renew_order',target_type='order',target_id=root_no,
            payload=payload,reason=data['receipt_note'],order_no=root_no,nonblocking_uuid=True,
            callback=lambda op:create_hourly(root,state['new_hours'],state['new_amount'],state['basis'],payload,op.actor,op))
        changes.append(dict(kind='new',operation_id=str(op.pk),renewal_order_no=op.result['renewal_order_no'],receipt_id=op.result['receipt_id'],
            original_hours=str(state['new_hours']),before_hours='0',after_hours=str(state['new_hours']),after_amount_yuan=payment))
    from .renewal_wages import apply_pending
    if changes:
        apply_pending(root,state,dto['wage_changes'],actor)
    result=dict(actor_id=actor.pk,operation_id=str(operation.pk),root_order_no=root_no,status='succeeded',
        no_change=str(target)==dto['current_hours'],before_hours=dto['current_hours'],after_hours=str(target),
        before_renewal_amount_yuan=dto['current_renewal_amount_yuan'],after_renewal_amount_yuan=dto['target_renewal_amount_yuan'],
        received_additional_yuan=payment,recorded_received_amount_yuan=single.text(Decimal(dto['recorded_received_amount_yuan'])+Decimal(payment)),
        pending_refund_yuan=dto['pending_refund_after_yuan'],wage_changes=dto['wage_changes'],changes=changes,completed_at=timezone.now().isoformat())
    return dict(before=dto,after=result,result=result)
