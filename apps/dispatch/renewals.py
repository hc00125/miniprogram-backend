"""Staff offline renewal: same purchase, same root timer and wage engine."""
from decimal import Decimal
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Max
from django.utils import timezone
from django.utils.crypto import salted_hmac
import json

from apps.common.money import money
from apps.orders.models import Order, OrderItem, OrderPlayer, OrderStatusLog
from apps.orders.renewals import generate_renewal_order_no, validate_fixed_price_items
from apps.staff_console.http import ConsoleError
from .models import DispatchReceipt


def find_root(order_no, lock=False):
    qs = Order.objects.select_for_update() if lock else Order.objects
    root = qs.filter(order_no=order_no).first()
    if root is None:
        raise ConsoleError('not_found', '订单不存在', 404)
    return root


def check_customer(root, lock=False):
    from django.contrib.auth import get_user_model
    from apps.accounts.models import ClientProfile
    from apps.accounts.access import ensure_account_operational
    from .models import Customer
    customer = Customer.objects.filter(pk=root.customer_id).first()
    if customer is None:
        raise ConsoleError('missing_customer','原单缺少独立老板档案，请人工核对',409)
    if root.boss_user_id is not None and customer.user_id is not None and root.boss_user_id != customer.user_id:
        raise ConsoleError('owner_conflict','原单老板账号与老板档案归属矛盾，请人工核对',409)
    ids = {pk for pk in (root.boss_user_id, customer.user_id) if pk is not None}
    for pk in sorted(ids):
        user = get_user_model().objects.get(pk=pk)
        if not user.is_active:
            raise ConsoleError('ineligible_customer','老板账号已停用，暂不能续单',423)
        qs = ClientProfile.objects.select_for_update() if lock else ClientProfile.objects
        profile = qs.filter(user_id=pk).first()
        user._state.fields_cache['client_profile'] = profile
        ensure_account_operational(user)
    return customer


def quote(root, units, actor, *, readonly=False):
    if type(units) is not int or not 1 <= units <= 10:
        raise ConsoleError('invalid_units', '续单份数只能为1到10的整数')
    if root.source != 'staff' or root.payment_method != 'staff_offline' or not root.paid:
        raise ConsoleError('ineligible_order', '仅支持已确认线下收款的客服订单', 409)
    if root.order_type != 'normal' or root.parent_order_id or root.status not in (Order.STATUS_READY_TO_START, Order.STATUS_IN_PROGRESS):
        raise ConsoleError('ineligible_order', '只能续已付款待开打或进行中的原单', 409)
    if readonly:
        from apps.staff_console.renewal_adjustments import check_customer_readonly
        customer = check_customer_readonly(root)
    else:
        customer = check_customer(root)
    receipt = DispatchReceipt.objects.filter(order=root).first()
    if not receipt or receipt.received_amount != money(root.total_amount):
        raise ConsoleError('receipt_mismatch', '原单缺少一致的线下实收回执，请人工核对', 409)
    if root.renewal_orders.filter(status=Order.STATUS_PENDING_PAYMENT, paid=False).exists():
        raise ConsoleError('pending_renewal', '原单仍有待支付续单，请先处理原续单，不能改记线下收款', 409)
    from apps.orders.cancellation_models import OrderReplacementState
    if OrderReplacementState.objects.filter(order=root).exclude(status=OrderReplacementState.STATUS_RESOLVED).exists():
        raise ConsoleError('pending_replacement', '陪玩退出或补位事项尚未处理完成，暂不能续单', 409)
    from apps.earnings.commission_policy import has_purchase_commission
    from apps.earnings.models import PlayerEarning
    from apps.payments.models import Payment, Refund
    from django.db.models import Q

    family = Q(order=root) | Q(order__parent_order=root)
    if (root.surcharge_guarded or root.surcharges.exists() or Payment.objects.filter(family).exists()
            or Refund.objects.filter(family).exclude(status=Refund.STATUS_FAILED).exists()
            or PlayerEarning.objects.filter(family).exists()):
        raise ConsoleError('financial_anomaly','原单存在支付、退款、加价或工资记录，请人工核对',409)
    if root.staff_custom_snapshot:
        from .custom_purchase import original_purchase
        original_purchase(root,hourly=True)
    item, amount = validate_fixed_price_items(root, units)
    renewal_amount = money(amount * units)
    # DispatchReceipt.received_amount is Decimal(12, 2), also the existing
    # offline dispatch ceiling. Never sign a quote its receipt cannot store.
    if renewal_amount > Decimal('9999999999.99'):
        raise ConsoleError('renewal_amount_exceeded','本次续单金额超过线下收款回执上限9999999999.99，请减少份数并重新核价',409)
    members = list(root.order_players.order_by('id'))
    if len(members) != root.required_players or any(m.status != '已接单' for m in members):
        raise ConsoleError('incomplete_lineup', '原单当前有效阵容不完整或已有成员完成', 409)
    sources = root.commission_sources_snapshot
    # Legacy empty sources may use frozen member rates. Nonempty sources must
    # have the shape expected by the inherited purchase/earnings readers.
    if sources and (not isinstance(sources, list) or any(not isinstance(row, dict) for row in sources)):
        raise ConsoleError('invalid_commission_snapshot','原单冻结抽成证据格式异常，请人工核对',409)
    if root.commission_policy not in ('product-spec-v1','standard25-mini16-v1') or any(not has_purchase_commission(m) for m in members):
        raise ConsoleError('missing_commission','原单缺少冻结抽成证据，请人工核对',409)
    hours = Decimal(str(root.booked_hours))
    if not hours.is_finite() or hours <= 0:
        raise ConsoleError('invalid_duration', '原单缺少有效购买时长，请人工核对', 409)
    children = list(root.renewal_orders.order_by('id').values('id','status','paid','total_amount','booked_hours','renewal_index'))
    paid = [r for r in children if r['paid'] and r['status'] == Order.STATUS_COMPLETED]
    total_hours = hours + sum((Decimal(str(r['booked_hours'])) for r in paid), Decimal('0'))
    snapshot = {'actor':actor.pk, 'root':{f:getattr(root,f) for f in (
        'pk','order_no','source','customer_id','boss_user_id','payment_method','paid','status','package_id','spec_id',
        'package_name_snapshot','spec_name_snapshot','spec_price_snapshot','total_amount','booked_hours','required_players',
        'commission_policy','commission_rate_snapshot','commission_sources_snapshot','fulfillment_mode','target_player_id')},
        'item':{f:getattr(item,f) for f in ('pk','package_id','spec_id','unit_price','quantity','amount')},
        'members':[{f:getattr(m,f) for f in ('pk','player_id','status','commission_rate_snapshot','commission_source_index')} for m in members],
        'children':children, 'units':units, 'customer_user_id':customer.user_id,
        'receipt':[receipt.pk,str(receipt.received_amount)]}
    version = salted_hmac('staff-offline-renewal-v1', json.dumps(snapshot,cls=DjangoJSONEncoder,sort_keys=True,separators=(',',':')), algorithm='sha256').hexdigest()
    return {'actor_id':actor.pk, 'order_no':root.order_no, 'units':units, 'unit_booked_hours':format(hours.normalize(),'f'),
        'added_booked_hours':format((hours*units).normalize(),'f'), 'total_amount_yuan':format(renewal_amount,'.2f'),
        'renewal_count':len(paid), 'renewal_paid_amount_yuan':format(sum((money(r['total_amount']) for r in paid),Decimal('0')),'.2f'),
        'total_booked_hours':format(total_hours.normalize(),'f'), 'quote_version':version}


def detail_fields(root, actor):
    from rest_framework.exceptions import APIException
    reason = ''
    try:
        quote(root, 1, actor, readonly=True)
    except ConsoleError as exc:
        reason = exc.message
    except APIException as exc:
        reason = str(exc.detail.get('detail',exc.detail) if isinstance(exc.detail,dict) else exc.detail)
    paid = list(root.renewal_orders.filter(order_type='renewal',paid=True,status=Order.STATUS_COMPLETED).order_by('renewal_index'))
    extra_amount = sum((money(o.total_amount) for o in paid),Decimal('0'))
    extra_hours = sum((Decimal(str(o.booked_hours)) for o in paid),Decimal('0'))
    summary = {'renewal_count':len(paid),'unit_booked_hours':format(Decimal(str(root.booked_hours)).normalize(),'f'),
        'renewal_paid_amount_yuan':format(extra_amount,'.2f'),
        'renewal_booked_hours':format(extra_hours.normalize(),'f'),
        'total_paid_amount_yuan':format(money(root.total_amount)+extra_amount,'.2f'),
        'total_booked_hours':format((Decimal(str(root.booked_hours))+extra_hours).normalize(),'f'),
        'renewals':[{'order_no':o.order_no,'index':o.renewal_index,'amount_yuan':format(money(o.total_amount),'.2f'),
                    'booked_hours':format(Decimal(str(o.booked_hours)).normalize(),'f'),'payment_method':o.payment_method} for o in paid]}
    from apps.staff_console.renewal_details import adjustment_detail
    details = adjustment_detail(root,actor)
    summary.update(effective_service_amount_yuan=details['effective_service_amount_yuan'],
                   recorded_received_amount_yuan=details['recorded_received_amount_yuan'])
    from apps.staff_console.renewal_totals import detail_fields as total_detail_fields
    details.update(total_detail_fields(root,actor))
    return dict(**details,can_renew_dispatch=not bool(reason),renewal_block_reason=reason,renewal_summary=summary,
                payment_method=root.payment_method,order_type=root.order_type,parent_order_no=root.parent_order.order_no if root.parent_order_id else None)


def confirm(root, data, actor, operation):
    identity = getattr(actor, '_renewal_identity', None)
    if identity is None or root.boss_user_id != identity['boss_user_id'] or root.customer_id != identity['customer_id']:
        raise ConsoleError('identity_changed','原单老板关联已变化，请重新核实',409)
    check_customer(root, lock=True)
    q = quote(root, data['units'], actor)
    if q['quote_version'] != data['quote_version'] or q['total_amount_yuan'] != data['received_amount_yuan']:
        raise ConsoleError('quote_changed','原单或报价已变化，请核对原请求后重新核价',409)
    fields = ('boss_user_id','customer_id','boss_wechat','game_id','package_id','spec_id','package_name_snapshot','spec_name_snapshot',
        'spec_price_snapshot','required_players','designated_types','designated_players','fulfillment_mode','target_player_id','target_player_name_snapshot',
        'pricing_mode','composition_sku_id','composition_key','composition_virtual_spec_id','composition_price_per_hour','is_custom','custom_price',
        'kook_room_number','kook_room_updated_at','kook_room_updated_by_id')
    index = (root.renewal_orders.aggregate(n=Max('renewal_index'))['n'] or 0) + 1
    now = timezone.now()
    from .custom_purchase import renewal_snapshot
    child = Order.objects.create(staff_custom_snapshot=renewal_snapshot(root,q['added_booked_hours'],q['total_amount_yuan'],operation),**{f:getattr(root,f) for f in fields}, order_no=generate_renewal_order_no(),
        source='staff', created_by=actor, order_type='renewal', parent_order=root, renewal_index=index,
        boss_note=f'原单 {root.order_no} 第{index}次线下收款续单', total_price_per_hour=float(root.staff_custom_snapshot['unit_price_yuan']) if root.staff_custom_snapshot else root.total_amount,
        total_amount=float(q['total_amount_yuan']), booked_hours=float(q['added_booked_hours']),
        paid=True, status=Order.STATUS_COMPLETED, payment_method='staff_offline', payment_confirmed_at=now, payment_confirmed_by=actor,
        end_time=now, duration_minutes=max(1,int(Decimal(q['added_booked_hours'])*60)))
    item = root.items.get()
    OrderItem.objects.create(order=child, **{f:getattr(item,f) for f in ('package_id','spec_id','package_name','spec_name','spec_display_name','unit_price','image_url','description','sort_order')},
        quantity=item.quantity*data['units'], amount=float(q['total_amount_yuan']))
    for member in root.order_players.order_by('id'):
        copied = OrderPlayer.objects.create(order=child, player_id=member.player_id, is_designated=member.is_designated,
            designated_type_id=member.designated_type_id, status='已完成', room_join_status=OrderPlayer.ROOM_ENTRY_WAIVED)
        # Model.save's default adds an invitation deadline; a paid renewal has no invitation.
        OrderPlayer.objects.filter(pk=copied.pk).update(room_join_deadline=None)
    receipt = DispatchReceipt.objects.create(order=child, request_key=operation.pk, request_digest=operation.request_digest,
        received_amount=Decimal(q['total_amount_yuan']), receipt_note=data['receipt_note'], created_by=actor)
    for order in (root,child):
        OrderStatusLog.objects.create(order=order,from_status=order.status,to_status=order.status,operator=actor,
            reason=f'线下收款续单 {child.order_no}：实收¥{q["total_amount_yuan"]}，追加{q["added_booked_hours"]}小时；原计时不变，未扣钻石')
    result = dict(actor_id=actor.pk,operation_id=str(operation.pk),order_no=root.order_no,renewal_order_no=child.order_no,
        renewal_index=index,units=data['units'],received_amount_yuan=q['total_amount_yuan'],added_booked_hours=q['added_booked_hours'],
        receipt_id=receipt.pk,status='succeeded')
    return {'before':q,'after':result,'result':result}
