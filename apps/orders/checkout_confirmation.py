"""Keep an order's cash confirmation and explicit cancellation together.

Cash queries run after the cancellation intent commits, outside row locks.
This module never dispatches currency_pay and never refunds money.
"""
from django.db import transaction
from django.db.models import Q, F
from django.utils import timezone
from rest_framework.exceptions import ValidationError, PermissionDenied

from apps.payments.services import amount_to_cents
from apps.wallet.models import RechargeOrder
from .models import Order

CANCELLATION_KEY = 'checkout_cancellation'


def linked_recharges(order):
    return RechargeOrder.objects.filter(profile__user_id=order.boss_user_id,
        product__isnull=True, channel__in=(RechargeOrder.CHANNEL_WECHAT_VIRTUAL, RechargeOrder.CHANNEL_MOCK)).filter(
        Q(checkout_order_no=order.order_no) | Q(notify_payload__checkout_order_no=order.order_no)
    ).order_by('id')


def cash_state(recharge):
    if recharge.status in (RechargeOrder.STATUS_PAID, RechargeOrder.STATUS_CREDITED):
        return 'paid'
    stored = dict(recharge.notify_payload or {})
    if dict(stored.get(CANCELLATION_KEY) or {}).get('cash_query_status') == 'checking':
        return 'unknown'
    data = stored.get('query_order') or {}
    if (data.get('status') in (1, 6) and data.get('order_fee') == amount_to_cents(recharge.amount)
        and data.get('paid_fee') == 0 and not data.get('paid_time')
        and (not data.get('order_id') or data['order_id'] == recharge.recharge_no)):
        return 'unpaid'
    return 'unknown'


def ensure_checkout_not_cancel_requested(order):
    """Under the order lock, before a new reservation/first dispatch."""
    if linked_recharges(order).filter(notify_payload__has_key=CANCELLATION_KEY).exists():
        raise ValidationError({'code': 'CHECKOUT_CANCEL_REQUESTED',
            'detail': '取消申请已记录，不再发起本单扣钻'})


def lock_checkout_for_recharge(profile, order_no):
    """Use the same order eligibility at cashier creation and final spend."""
    if not order_no:
        return None
    order = Order.objects.select_for_update().filter(order_no=order_no, boss_user_id=profile.user_id).first()
    if not order or order.paid or order.status != Order.STATUS_PENDING_PAYMENT:
        raise ValidationError({'code': 'ORDER_NOT_ELIGIBLE', 'detail': '当前订单已不能继续支付，请刷新订单'})
    ensure_checkout_not_cancel_requested(order)
    from apps.wallet.order_spend import guard_order
    guard_order(order)
    prior = linked_recharges(order).filter(status__in=('paid', 'credited')).first()
    if prior:
        raise ValidationError({'detail': '该订单的微信付款已经成功，正在确认订单状态，请勿重复支付',
            'payment_no': prior.recharge_no})
    return order


def checkout_payment_payload(order):
    recharges = list(linked_recharges(order))
    requested = [r for r in recharges if dict(r.notify_payload or {}).get(CANCELLATION_KEY)]
    if requested:
        states = [cash_state(r) for r in requested]
        paid = order.paid or 'paid' in states
        status, detail = 'cancel_pending', '取消申请已记录，款项正在核实'
        if order.status == Order.STATUS_CANCELLED:
            status = 'cancelled_paid' if paid else 'cancelled_checking' if 'unknown' in states else 'cancelled_unpaid'
            detail = '订单已取消，已收款待客服处理' if paid else '订单已取消，款项正在核实' if 'unknown' in states else '订单已取消'
        if order.paid:
            detail = '订单已付款，取消申请待客服处理'
        return {'status': status, 'detail': detail, 'payment_no': requested[-1].recharge_no,
                'cancel_requested': True}
    if not order.paid and recharges:
        latest = recharges[-1]
        if latest.status in ('created', 'paying', 'paid', 'credited') and cash_state(latest) != 'unpaid':
            return {'status': 'confirming', 'detail': '支付确认中', 'payment_no': latest.recharge_no,
                    'cancel_requested': False}
    return None


def _write_cancellation(recharge, intent, status=None):
    stored = dict(recharge.notify_payload or {})
    current = dict(stored.get(CANCELLATION_KEY) or intent)
    if status:
        current.update(status=status, checked_at=timezone.now().isoformat())
    stored[CANCELLATION_KEY] = current
    RechargeOrder.objects.filter(pk=recharge.pk).update(notify_payload=stored, updated_at=timezone.now())
    recharge.notify_payload = stored


def finish_requested_cancellation(order_id):
    """Only local state changes; may be called after a later cash query."""
    from apps.wallet.order_spend import guard_order
    from .services import cancel_order
    from .surcharge_models import OrderSurcharge
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_id)
        if not linked_recharges(order).filter(notify_payload__has_key=CANCELLATION_KEY).exists():
            return None
        if not order.paid:
            try:
                # Keep the existing order -> wallet -> attempt lock order.
                # Do not hold a recharge row while waiting for the wallet.
                guard_order(order, cancel=True)
            except ValidationError:
                return checkout_payment_payload(order)
        recharges = list(linked_recharges(order).select_for_update())
        requested = [r for r in recharges if dict(r.notify_payload or {}).get(CANCELLATION_KEY)]
        if not requested:
            return None
        intent = dict(requested[0].notify_payload[CANCELLATION_KEY])
        if order.paid:
            for recharge in requested:
                _write_cancellation(recharge, intent, 'paid_review')
            return checkout_payment_payload(order)
        states = [cash_state(r) for r in requested]
        if 'unknown' in states and order.status != Order.STATUS_CANCELLED:
            return checkout_payment_payload(order)
        if order.status != Order.STATUS_CANCELLED:
            if order.surcharge_guarded or order.status not in (Order.STATUS_WAITING, Order.STATUS_PENDING_PAYMENT):
                return checkout_payment_payload(order)
            if OrderSurcharge.objects.filter(order=order).filter(
                Q(status__in=('processing', 'unknown')) |
                Q(status__in=('paid', 'partially_refunded'), amount_diamonds__gt=F('refunded_diamonds'))
            ).exists():
                return checkout_payment_payload(order)
            if order.payments.filter(status__in=('paying', 'paid')).exists():
                return checkout_payment_payload(order)
            from django.contrib.auth import get_user_model
            operator = get_user_model().objects.get(pk=intent['operator_id'])
            order = cancel_order(order, reason=intent['reason'], operator=operator)
        for recharge in requested:
            state = cash_state(recharge)
            _write_cancellation(recharge, intent, 'paid_review' if state == 'paid' else
                'cancelled_unpaid' if state == 'unpaid' else 'checking')
        return checkout_payment_payload(order)


def request_checkout_cancellation(order, operator, reason=''):
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if not (operator.is_authenticated and (operator.is_staff or order.boss_user_id == operator.pk)):
            raise PermissionDenied('无权操作此订单')
        recharges = list(linked_recharges(order).select_for_update())
        if not recharges:
            return None
        intent = {'requested_at': timezone.now().isoformat(), 'operator_id': operator.pk,
                  'reason': reason or '老板主动取消', 'status': 'checking'}
        for recharge in recharges:
            _write_cancellation(recharge, intent)
    return refresh_requested_cancellation(order)


def refresh_requested_cancellation(order):
    from apps.wallet.coin_recharge import query_coin_recharge
    # A previous unpaid observation is not the result of this cash check.
    with transaction.atomic():
        Order.objects.select_for_update().get(pk=order.pk)
        for recharge in linked_recharges(order).filter(notify_payload__has_key=CANCELLATION_KEY).select_for_update():
            if recharge.status not in ('paid', 'credited'):
                stored = dict(recharge.notify_payload or {})
                stored[CANCELLATION_KEY] = {**stored[CANCELLATION_KEY], 'cash_query_status': 'checking'}
                RechargeOrder.objects.filter(pk=recharge.pk).update(notify_payload=stored, updated_at=timezone.now())
    # No transaction spans the provider call. An exception does not erase the
    # committed cancellation intent; subsequent confirmation can finish it.
    for recharge in linked_recharges(order).filter(notify_payload__has_key=CANCELLATION_KEY):
        try:
            query_coin_recharge(recharge.recharge_no, order.boss_user)
        except Exception:
            # Unknown cash stays pending. No financial payload/credential logs.
            continue
    return finish_requested_cancellation(order.pk)


def after_checkout_cash_query(recharge):
    if dict(recharge.notify_payload or {}).get(CANCELLATION_KEY):
        order_no = recharge.checkout_order_no or dict(recharge.notify_payload or {}).get('checkout_order_no')
        order_id = Order.objects.filter(order_no=order_no, boss_user_id=recharge.profile.user_id).values_list('pk', flat=True).first()
        if order_id:
            from django.db import connection
            if connection.in_atomic_block:
                transaction.on_commit(lambda: finish_requested_cancellation(order_id))
            else:
                finish_requested_cancellation(order_id)
                recharge.refresh_from_db()
    return recharge


def recharge_checkout_state(recharge):
    """Owner-visible DTO; credited cash never disguises a cancelled order."""
    order_no = recharge.checkout_order_no or dict(recharge.notify_payload or {}).get('checkout_order_no')
    if not order_no:
        return {}
    order = Order.objects.filter(order_no=order_no, boss_user_id=recharge.profile.user_id).first()
    requested = bool(dict(recharge.notify_payload or {}).get(CANCELLATION_KEY)) or bool(order and order.status == Order.STATUS_CANCELLED)
    data = {'cash_payment_status': cash_state(recharge), 'checkout_cancel_requested': requested,
            'can_finalize': bool(order and not order.paid and order.status == Order.STATUS_PENDING_PAYMENT and not requested)}
    if requested:
        summary = checkout_payment_payload(order) if order else None
        data.update(cash_status=recharge.status,
            status='cancelled' if order and order.status == Order.STATUS_CANCELLED else 'cancel_pending',
            checkout_payment=summary,
            detail=summary['detail'] if summary else '取消申请已记录，款项正在核实')
    return data
