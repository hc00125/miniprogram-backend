"""Target retained hours, not a new purchase or a real refund.

Preview is read-only; commit uses the shipped child projection and wage reader.
Original purchase evidence is sealed on first mutation, never reconstructed from
an adjusted amount. The root timer is evidence only and is never changed here.
"""
import json
import re
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.dispatch.models import Customer, DispatchReceipt
from apps.orders.models import Order, OrderItem, OrderPlayer, OrderStatusLog
from apps.earnings.models import PlayerEarning, PlayerWallet, OrderCommissionOverride, WithdrawalAllocation
from apps.earnings.settlements import split_money, get_commission_rate
from apps.earnings.wallet import qmoney
from .http import ConsoleError
from .models import Operation, RenewalPurchase, RenewalAdjustment

ZERO = Decimal('0.00')
FIXED = ('id','order_no','parent_order_id','renewal_index','source','paid','payment_method',
    'customer_id','boss_user_id','package_id','spec_id','required_players','commission_policy',
    'commission_rate_snapshot','commission_sources_snapshot','pricing_mode','fulfillment_mode','target_player_id')
MEMBER = ('id','player_id','is_active','commission_rate_snapshot','commission_source_index','grab_time')
ITEM = ('id','package_id','spec_id','unit_price','quantity','amount')


def normalized(value):
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder, allow_nan=False))


def fields(obj, names):
    return normalized({key:getattr(obj,key) for key in names})


def fail(code, reason):
    raise ConsoleError(code, reason, 409)


def decimal(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError()
        return result
    except (InvalidOperation, ValueError, TypeError):
        fail('invalid_source','原始数值证据异常，请人工核对')


def money(value):
    result = decimal(value)
    if result != qmoney(result) or result < ZERO:
        fail('invalid_source','金额不能精确到分，请人工核对')
    return qmoney(result)


def text(value):
    return format(value, '.2f')


def hours_input(value):
    if not isinstance(value,str) or not re.fullmatch(r'0|[1-9][0-9]{0,8}',value):
        raise ConsoleError('invalid_target_hours','目标时长必须是规范的非负整小时字符串')
    return int(value)


def find_child(order_no):
    child = Order.objects.filter(order_no=order_no).first()
    if child is None:
        raise ConsoleError('not_found','续单不存在',404)
    if child.order_type != 'renewal' or not child.parent_order_id:
        raise ConsoleError('invalid_renewal','请选择一笔续单',400)
    return child


def check_customer_readonly(root):
    """Never call the legacy auto-unban helper, even on GET or preview."""
    customer = Customer.objects.filter(pk=root.customer_id).first()
    if customer is None:
        raise ConsoleError('missing_customer','原单缺少老板档案，请人工核对',409)
    if root.boss_user_id and customer.user_id and root.boss_user_id != customer.user_id:
        raise ConsoleError('owner_conflict','原单与老板档案归属不一致',409)
    from apps.accounts.models import ClientProfile
    for pk in sorted({x for x in (root.boss_user_id,customer.user_id) if x is not None}):
        user = get_user_model().objects.filter(pk=pk).first()
        profile = ClientProfile.objects.filter(user_id=pk).first()
        if user is None or not user.is_active or (profile and profile.account_status != 'active'):
            raise ConsoleError('account_restricted','老板账号已停用、暂停或封禁，请先核实账户限制',423)
    return customer


def original_receipt(child):
    receipt = DispatchReceipt.objects.filter(order=child).first()
    op = Operation.objects.filter(pk=receipt.request_key).first() if receipt else None
    if not op or op.status != 'succeeded' or op.action != 'dispatch.renew_order':
        fail('missing_purchase','缺少原续单操作及收款回执，请人工核对')
    r, b, p = op.result, op.before, op.payload
    root = child.parent_order
    if (op.target_type != 'order' or op.target_id != root.order_no or op.order_no != root.order_no
            or op.actor_id != receipt.created_by_id or receipt.request_digest != op.request_digest
            or r.get('actor_id') != op.actor_id or r.get('operation_id') != str(op.pk)
            or r.get('order_no') != root.order_no or r.get('renewal_order_no') != child.order_no
            or r.get('receipt_id') != receipt.pk or r.get('renewal_index') != child.renewal_index
            or r.get('status') != 'succeeded' or p.get('received') is not True):
        fail('purchase_conflict','原续单操作与收款身份不一致')
    if root.staff_custom_snapshot:
        from apps.dispatch.custom_purchase import original_purchase
        original_purchase(root,hourly=True)
    original_hours = decimal(r.get('added_booked_hours'))
    amount = money(r.get('received_amount_yuan'))
    if (original_hours <= 0 or original_hours != original_hours.to_integral_value()
            or amount <= 0 or receipt.received_amount != amount
            or b.get('added_booked_hours') != r.get('added_booked_hours')
            or b.get('total_amount_yuan') != r.get('received_amount_yuan')
            or p.get('received_amount_yuan') != r.get('received_amount_yuan')):
        fail('purchase_conflict','原购买时长或实收金额证据不一致')
    if p.get('pricing_basis') == 'frozen-hour-v1':
        # Explicitly hourly; never reinterpret legacy units as hours.
        root_items = list(root.items.all())
        if len(root_items) != 1:
            fail('unsupported_source','按小时原购买必须保留单一冻结商品证据')
        hourly = money(b.get('hourly_amount_yuan'))
        if (p.get('hours') != str(int(original_hours)) or 'units' in p
                or b.get('pricing_basis') != p['pricing_basis'] or r.get('pricing_basis') != p['pricing_basis']
                or r.get('parent_operation_id') != p.get('parent_operation_id')
                or hourly * original_hours != amount
                or hourly * decimal(root.booked_hours) != money(root.total_amount)
                or b.get('basis',{}).get('root') != fields(root,FIXED+('booked_hours','total_amount','pricing_mode','is_custom'))
                or b.get('basis',{}).get('item') != fields(root_items[0],ITEM)):
            fail('purchase_conflict','按小时购买的冻结基准或原收款证据不一致')
    elif (type(p.get('units')) is not int or not 1 <= p['units'] <= 10 or r.get('units') != p['units']
            or decimal(b.get('unit_booked_hours')) * p['units'] != original_hours
            or decimal(root.booked_hours) * p['units'] != original_hours
            or money(root.total_amount) * p['units'] != amount):
        fail('purchase_conflict','原整份购买证据不一致')
    if root.staff_custom_snapshot:
        from apps.dispatch.custom_purchase import renewal_snapshot
        if child.staff_custom_snapshot!=renewal_snapshot(root,int(original_hours),amount,op): fail('purchase_conflict','续单不可变购买合同与其原操作不一致')
    return receipt, op, int(original_hours), amount


def source(child):
    """Validate original Operation+Receipt and the still-effective projection."""
    root = child.parent_order
    receipt, op, original_hours, amount = original_receipt(child)
    purchase = RenewalPurchase.objects.filter(order=child).first()
    last = purchase.adjustments.order_by('-version').first() if purchase else None
    if purchase and not last:
        fail('source_drift','原购买快照缺少完整调整事件')
    current = last.after_hours if last else original_hours
    effective = last.after_amount if last else amount
    expected_status = Order.STATUS_COMPLETED if current else Order.STATUS_CANCELLED
    if (child.source != 'staff' or child.payment_method != 'staff_offline' or not child.paid
            or child.status != expected_status or decimal(child.booked_hours) != current
            or money(child.total_amount) != effective):
        fail('untracked_cancellation' if child.status == Order.STATUS_CANCELLED and not purchase else 'source_drift',
            '历史手工取消或有效金额已被修改，不能作为本机制的零时长恢复')
    root_items, items = list(root.items.all()), list(child.items.all())
    if len(root_items) != 1 or len(items) != 1:
        fail('unsupported_source','仅支持单一固定商品，合并商品请人工核对')
    ri, item = root_items[0], items[0]
    hourly = op.payload.get('pricing_basis') == 'frozen-hour-v1'
    quantity = original_hours if hourly else ri.quantity * op.payload['units']
    per_hour_qty = Decimal(quantity) / original_hours
    per_hour_amount = amount / original_hours
    if (per_hour_qty != per_hour_qty.to_integral_value() or per_hour_amount != qmoney(per_hour_amount)
            or quantity <= 0 or item.quantity != int(per_hour_qty) * current
            or money(item.amount) != effective or money(ri.amount) != money(root.total_amount)
            or money(ri.unit_price) * ri.quantity != money(ri.amount)
            or money(item.unit_price) * quantity != amount
            or (item.package_id,item.spec_id) != (ri.package_id,ri.spec_id)
            or money(item.unit_price) != (per_hour_amount if hourly else money(ri.unit_price))):
        fail('unrepresentable_hours','原商品数量与整小时/每小时金额不能精确对应，不能取整调整')
    members = list(OrderPlayer.all_objects.filter(order=root).order_by('id'))
    children = list(OrderPlayer.all_objects.filter(order=child).order_by('id'))
    if (len(members) != root.required_players or len(children) != len(members)
            or any(not m.is_active for m in members+children)
            or [(m.player_id,m.commission_rate_snapshot,m.commission_source_index) for m in members]
            != [(m.player_id,m.commission_rate_snapshot,m.commission_source_index) for m in children]):
        fail('unsupported_roster','原阵容、历史成员或抽成不一致，换人/退出订单请人工核对')
    if (root.commission_policy not in ('product-spec-v1','standard25-mini16-v1')
            or child.commission_policy != root.commission_policy
            or child.commission_sources_snapshot != root.commission_sources_snapshot
            or child.commission_rate_snapshot != root.commission_rate_snapshot
            or any(m.commission_rate_snapshot is None for m in members)):
        fail('unsupported_commission','缺少可证实的冻结抽成，混合购买来源请人工核对')
    sources=root.commission_sources_snapshot
    if not isinstance(sources,list):
        fail('unsupported_commission','原冻结购买抽成来源格式异常')
    if sources:
        if (len(sources)!=len(members) or any(not isinstance(row,dict) or row.get('kind')=='revenue' for row in sources)):
            fail('unsupported_commission','混合来源或购买名额不完整，请人工核对')
        rates=[decimal(row.get('rate')) for row in sources]
        if (any(not 0<=rate<=100 for rate in rates) or len(set(rates))!=1
                or root.commission_rate_snapshot!=rates[0]
                or any(row.get('package_id')!=root.package_id or row.get('spec_id')!=root.spec_id for row in sources)
                or sorted(m.commission_source_index for m in members if m.commission_source_index is not None)!=list(range(len(members)))):
            fail('unsupported_commission','购买来源、名额或抽成不一致，混合来源请人工核对')
        if any(m.commission_rate_snapshot!=rates[m.commission_source_index]
                or sources[m.commission_source_index].get('player_id') not in (None,m.player_id) for m in members):
            fail('unsupported_commission','原成员冻结抽成与购买来源不一致')
    elif root.commission_rate_snapshot is None or any(m.commission_rate_snapshot!=root.commission_rate_snapshot for m in members):
        fail('unsupported_commission','历史原单缺少可相互核对的冻结抽成来源')
    snapshot = dict(root=fields(root,FIXED+('booked_hours','total_amount')), child=fields(child,FIXED),
        root_item=fields(ri,ITEM), item=dict(fields(item,ITEM), quantity=quantity, amount=float(amount)),
        members=[fields(m,MEMBER) for m in members], child_members=[fields(m,MEMBER) for m in children],
        receipt=fields(receipt,('id','request_key','request_digest','received_amount','created_by_id','receipt_note')),
        original_status=Order.STATUS_COMPLETED, original_paid=True, original_operation_id=str(op.pk))
    if purchase and (purchase.snapshot != snapshot or purchase.original_hours != original_hours
            or purchase.original_amount != amount or purchase.received_amount != receipt.received_amount
            or purchase.original_operation_id != op.pk or purchase.receipt_id != receipt.pk or purchase.root_id != root.pk):
        fail('source_drift','原始购买、收款、商品或成员证据发生漂移，请人工核对')
    return dict(purchase=purchase,last=last,snapshot=snapshot,receipt=receipt,operation=op,
        original_hours=original_hours,original_amount=amount,current=current,amount=effective,
        hourly_amount=per_hour_amount,hourly_quantity=int(per_hour_qty),item=item,members=members,
        version=last.version if last else 0)


def elapsed_seconds(root):
    if root.status == Order.STATUS_READY_TO_START:
        if any((root.timer_started_at,root.start_time,root.end_time,root.is_paused,root.last_paused_at,root.paused_duration)):
            fail('invalid_timer','待开打订单存在不一致的计时证据')
        return Decimal('0')
    if root.status not in (Order.STATUS_IN_PROGRESS,Order.STATUS_COMPLETED):
        fail('ineligible_root','原单状态不支持自动调整')
    cutoff = root.end_time if root.status == Order.STATUS_COMPLETED else timezone.now()
    if (not cutoff or not root.timer_started_at or root.start_time != root.timer_started_at
            or root.timer_started_at > cutoff or root.paused_duration is None or root.paused_duration < 0
            or (root.status == Order.STATUS_IN_PROGRESS and root.end_time is not None)
            or bool(root.last_paused_at) != root.is_paused
            or (root.status == Order.STATUS_COMPLETED and root.is_paused)):
        fail('invalid_timer','原单计时、暂停或完成时间缺失/不一致')
    total = Decimal(str((cutoff-root.timer_started_at).total_seconds()))
    paused = Decimal(root.paused_duration)
    if root.is_paused:
        if not root.timer_started_at <= root.last_paused_at <= cutoff:
            fail('invalid_timer','暂停时间超出原单服务区间')
        paused += Decimal(str((cutoff-root.last_paused_at).total_seconds()))
    if paused > total:
        fail('invalid_timer','累计暂停时间超过原单计时')
    return total-paused


def eligibility(root, child, s, target):
    from apps.payments.models import Payment, Refund
    from apps.orders.cancellation_models import OrderReplacementState, PlayerCancellationRecord
    if (root.source != 'staff' or root.payment_method != 'staff_offline' or not root.paid
            or root.order_type != 'normal' or root.parent_order_id):
        fail('ineligible_root','仅支持原始已收款的客服普通订单')
    family = Q(order=root) | Q(order__parent_order=root)
    if Refund.objects.filter(family).exists():
        fail('refund_unknown','存在退款记录，实际退款状态不能由本机制推断，请人工核对')
    if Payment.objects.filter(family).exists() or root.surcharge_guarded or root.surcharges.exists():
        fail('unsupported_finance','混合支付或加价订单请人工核对')
    if (root.staff_roster_changes.exists() or OrderReplacementState.objects.filter(order=root).exists()
            or PlayerCancellationRecord.objects.filter(order=root).exists()):
        fail('unsupported_roster','换人、退出或补位历史订单请人工核对')
    if OrderCommissionOverride.objects.filter(order=root).exists():
        fail('unsupported_commission','人工改抽成订单请人工核对')
    root_receipt = DispatchReceipt.objects.filter(order=root).first()
    if not root_receipt or root_receipt.received_amount != money(root.total_amount):
        fail('source_drift','原单实收与购买金额不一致')
    prefix = decimal(root.booked_hours)
    total = money(root.total_amount)
    selected_prefix = None
    family_versions = []
    for sibling in root.renewal_orders.order_by('renewal_index','id'):
        other = s if sibling.pk == child.pk else source(sibling)
        if sibling.pk == child.pk:
            selected_prefix = prefix
        prefix += other['current']
        total += other['amount']
        family_versions.append([sibling.pk,other['version'],other['current'],text(other['amount'])])
    elapsed = elapsed_seconds(root)
    boundary = (selected_prefix + min(s['current'],target)) * 3600

    expected_status = '已完成' if root.status == Order.STATUS_COMPLETED else '已接单'
    if any(m.status != expected_status for m in s['members']):
        fail('unsupported_roster','原单存在部分完成或不一致的成员履约状态')
    return total, family_versions, {'elapsed_seconds':str(elapsed),'boundary_seconds':str(boundary),'elapsed_gate_applied':False,
        'cutoff':root.end_time.isoformat() if root.end_time else None}


def wage_preview(root, s, total, target_amount):
    """Same split/rate/rounding as native completion and pending recalculation.

    Only homogeneous fixed-product snapshots reach this function. Historical
    manual amounts, reordered/incomplete earnings or nonpending money are not
    repriced. No wallet/config get_or_create, lazy release or default fee read.
    """
    from .renewal_wages import checked_wages
    return checked_wages(root,s,total,target_amount)


def build_preview(child, target, actor):
    root = child.parent_order
    check_customer_readonly(root)
    dto = dict(actor_id=actor.pk,root_order_no=root.order_no,renewal_order_no=child.order_no,target_hours=str(target),
        current_hours=format(decimal(child.booked_hours).normalize(),'f'),original_hours=None,
        target_amount_yuan=None,current_amount_yuan=text(money(child.total_amount)),original_received_amount_yuan=None,
        pending_refund_before_yuan=None,pending_refund_after_yuan=None,pending_refund_delta_yuan=None,amount_delta_yuan=None,
        wage_changes=[],hours_min='0',hours_step='1',hours_max=None,adjustment_version=0,
        can_submit=False,block_code='',block_reason='',quote_version='')
    s=None
    try:
        s=source(child)
        target_amount=s['hourly_amount']*target
        dto.update(original_hours=str(s['original_hours']),hours_max=str(s['original_hours']),
            adjustment_version=s['version'],target_amount_yuan=text(target_amount),
            original_received_amount_yuan=text(s['original_amount']),
            pending_refund_before_yuan=text(s['original_amount']-s['amount']),
            pending_refund_after_yuan=text(s['original_amount']-target_amount),
            pending_refund_delta_yuan=text(s['amount']-target_amount),amount_delta_yuan=text(target_amount-s['amount']))
        if target > s['original_hours']:
            fail('above_original_purchase','目标不能超过原购买时长；加购请使用新的续单')
        total, family_versions, proof = eligibility(root,child,s,target)
        dto['wage_changes'] = wage_preview(root,s,total,target_amount)
        dto['can_submit']=True
        # Running now/elapsed MUST NOT be signed: service boundary is rechecked
        # on commit. All mutable authoritative timer fields ARE signed.
        quote_state = dict(dto=dto,source=s['snapshot'],family=family_versions,wages=s['wage_quote'],
            timer=fields(root,('status','start_time','timer_started_at','end_time','paused_duration','last_paused_at','is_paused')))
        dto['quote_version'] = salted_hmac('renewal-hours-v1',json.dumps(quote_state,sort_keys=True,separators=(',',':')),algorithm='sha256').hexdigest()
        s['service_proof']=proof
    except ConsoleError as exc:
        if exc.status != 409:
            raise
        dto.update(can_submit=False,block_code=exc.code,block_reason=exc.message,wage_changes=[])
    return dto,s


def commit(child_no,data,actor,operation):
    child_hint=find_child(child_no)
    root=Order.objects.select_for_update(nowait=True).get(pk=child_hint.parent_order_id)
    child=Order.objects.select_for_update(nowait=True).get(pk=child_hint.pk)
    identity=getattr(actor,'_renewal_identity',None)
    if not identity or (root.pk,root.boss_user_id,root.customer_id,child.parent_order_id) != (
            identity['root_id'],identity['boss_user_id'],identity['customer_id'],identity['root_id']):
        fail('identity_changed','续单或原单老板关联已变化')
    child._state.fields_cache['parent_order']=root
    # Reserve every row before any financial write. NOWAIT prevents inversions
    # with legacy earning JOIN/order and wallet->earning withdrawal writers.
    family_ids=[root.pk]+list(root.renewal_orders.values_list('pk',flat=True))
    list(Order.objects.select_for_update(nowait=True).filter(pk__in=family_ids).order_by('pk'))
    list(OrderItem.objects.select_for_update(nowait=True).filter(order_id__in=family_ids).order_by('pk'))
    list(OrderPlayer.all_objects.select_for_update(nowait=True).filter(order_id__in=family_ids).order_by('pk'))
    list(DispatchReceipt.objects.select_for_update(no_key=True,nowait=True).filter(order_id__in=family_ids).order_by('pk'))
    list(RenewalPurchase.objects.select_for_update(nowait=True).filter(order_id__in=family_ids).order_by('pk'))
    earnings=list(PlayerEarning.objects.select_for_update(nowait=True).filter(order_id__in=family_ids).order_by('pk'))
    from apps.players.models import Player
    players=list(OrderPlayer.all_objects.filter(order=root).values_list('player_id',flat=True))
    list(Player.objects.select_for_update(no_key=True,nowait=True).filter(pk__in=players).order_by('pk'))
    list(PlayerWallet.objects.select_for_update(nowait=True).filter(player_id__in=players).order_by('pk'))
    list(WithdrawalAllocation.objects.select_for_update(nowait=True).filter(earning_id__in=[e.pk for e in earnings]).order_by('pk'))
    target=hours_input(data['target_hours'])
    dto,s=build_preview(child,target,actor)
    if not dto['can_submit']:
        fail(dto['block_code'],dto['block_reason'])
    if data['quote_version'] != dto['quote_version']:
        fail('quote_changed','报价或版本已变化，请保留原请求并重新核实')
    no_change=target==s['current']
    event=None
    if not no_change:
        purchase=s['purchase'] or RenewalPurchase.objects.create(order=child,root=root,
            original_operation=s['operation'],receipt=s['receipt'],original_hours=s['original_hours'],
            original_amount=s['original_amount'],received_amount=s['original_amount'],snapshot=s['snapshot'])
        with connection.cursor() as cursor:
            cursor.execute('SELECT txid_current()'); transaction_id=cursor.fetchone()[0]
        event=RenewalAdjustment.objects.create(purchase=purchase,operation=operation,version=s['version']+1,
            before_hours=s['current'],after_hours=target,before_amount=s['amount'],after_amount=dto['target_amount_yuan'],
            pending_refund=dto['pending_refund_after_yuan'],wage_changes=dto['wage_changes'],
            service_proof=s['service_proof'],transaction_id=transaction_id)
        Order.objects.filter(pk=child.pk).update(booked_hours=target,total_amount=Decimal(dto['target_amount_yuan']),
            status=Order.STATUS_COMPLETED if target else Order.STATUS_CANCELLED)
        OrderItem.objects.filter(pk=s['item'].pk).update(quantity=s['hourly_quantity']*target,amount=Decimal(dto['target_amount_yuan']))
        from .renewal_wages import apply_pending
        apply_pending(root,s,dto['wage_changes'],actor)
        for order in (root,child):
            OrderStatusLog.objects.create(order=order,from_status=order.status,
                to_status=(Order.STATUS_COMPLETED if target else Order.STATUS_CANCELLED) if order.pk==child.pk else root.status,
                operator=actor,reason=('续单时长调整 '+child.order_no+' '+str(s['current'])+'→'+str(target)+'小时；待线下退款¥'+dto['pending_refund_after_yuan']+'；'+data['reason'])[:200])
    result=dict(actor_id=actor.pk,operation_id=str(operation.pk),root_order_no=root.order_no,renewal_order_no=child.order_no,
        status='succeeded',no_change=no_change,adjustment_version=s['version']+(0 if no_change else 1),
        before_hours=str(s['current']),after_hours=str(target),before_amount_yuan=text(s['amount']),after_amount_yuan=dto['target_amount_yuan'],
        original_received_amount_yuan=text(s['original_amount']),pending_refund_yuan=dto['pending_refund_after_yuan'],
        refund_status='pending' if Decimal(dto['pending_refund_after_yuan']) else 'none',wage_changes=dto['wage_changes'],
        adjustment_id=event.pk if event else None,completed_at=timezone.now().isoformat())
    return dict(before=dto,after=result,result=result)
