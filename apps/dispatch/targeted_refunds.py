"""Unstarted targeted staff orders: cancellation is NOT a money transfer."""
from django.db import transaction
from django.db.models import F
from django.db.models.functions import Greatest
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from apps.orders.models import Order, OrderDesignation, OrderPlayer, OrderStatusLog
from apps.orders.cancel_signals import ORDER_PLAYER_CANCELLED_STATUS
from apps.orders.kook_notifications import order_event_boundary
from apps.players.models import Player
from .models import DispatchReceipt, TargetedDispatch, OfflineRefund
from .services import money, conflict


def evidence_error(order):
    receipt=DispatchReceipt.objects.filter(order=order).first()
    detail=TargetedDispatch.objects.filter(order=order).first()
    if order.staff_custom_snapshot:
        from .custom_purchase import original_purchase
        from apps.staff_console.http import ConsoleError
        try: original_purchase(order,receipt=receipt)
        except ConsoleError as exc: return exc.message
    elif (order.source!='staff' or order.payment_method!='staff_offline' or not order.paid
            or order.fulfillment_mode!='targeted' or not receipt or not detail
            or not order.created_by_id or receipt.created_by_id!=order.created_by_id
            or receipt.received_amount<=0 or money(receipt.received_amount)!=money(order.total_amount)
            or detail.snapshot.get('player_id')!=order.target_player_id
            or detail.snapshot.get('spec_id')!=order.spec_id
            or detail.snapshot.get('total_amount_yuan')!=str(money(receipt.received_amount))):
        return '专属线下收款证据缺失或不一致，请人工核对'
    if (order.payments.exists() or order.refunds.exists() or order.player_earnings.exists()
            or order.surcharge_guarded or order.surcharges.exists() or order.parent_order_id
            or order.order_type!=Order.ORDER_TYPE_NORMAL
            or order.renewal_orders.exclude(
                status=Order.STATUS_CANCELLED, booked_hours=0, total_amount=0).exists()):
        return '存在支付、退款、工资、加价或续单证据，不能按未开打线下全额处理'
    return ''


def block_reason(order):
    error=evidence_error(order)
    if error:return error
    if order.status!=Order.STATUS_IN_PROGRESS and (
            order.status not in (Order.STATUS_WAITING,Order.STATUS_READY_TO_START)
            or order.start_time or order.timer_started_at or order.end_time or order.duration_minutes
            or order.paused_duration or order.is_paused or order.order_players.filter(status='已完成').exists()):
        return '仅支持待接单、待开打或进行中的专属单；其他状态请人工核对'
    if order.status==Order.STATUS_IN_PROGRESS and not order.timer_started_at:
        return '缺少可信开打计时，请人工核对'
    return ''


def refund_data(refund):
    return {'id':refund.pk,'status':refund.status,'amount_yuan':str(money(refund.amount)),
        'reason':refund.reason,'created_at':refund.created_at,'completed_by':refund.completed_by_id,
        'completed_at':refund.completed_at,'note':refund.completion_note,
        'operation_id':str(refund.completion_operation_id) if refund.completion_operation_id else None,
        'notice':'仅登记人工线下退款，不执行转账或退钻'}


@transaction.atomic
@order_event_boundary
def cancel_offline_targeted(order, reason, operator=None):
    locked=Order.objects.select_for_update().get(pk=order.pk)
    error=evidence_error(locked)
    if error:raise ValidationError({'detail':error})
    existing=OfflineRefund.objects.filter(order=locked).first()
    if locked.status==Order.STATUS_CANCELLED:
        if not existing:raise ValidationError({'detail':'已取消但缺少线下退款义务，请人工核对'})
        order.status,order.canceled_at,order.cancel_reason=locked.status,locked.canceled_at,locked.cancel_reason
        return existing
    blocked=block_reason(locked)
    if blocked:conflict(blocked)
    before=locked.status;now=timezone.now()
    members=list(OrderPlayer.objects.select_for_update().filter(order=locked).exclude(status=ORDER_PLAYER_CANCELLED_STATUS).order_by('pk'))
    timer_fields=[]
    if before==Order.STATUS_IN_PROGRESS:
        from .inservice_cancel import stop_inservice
        timer_fields=stop_inservice(locked,members,now,operator)
        from apps.orders.cancellation_models import OrderReplacementState
        OrderReplacementState.objects.filter(order=locked).exclude(status=OrderReplacementState.STATUS_RESOLVED).update(
            status=OrderReplacementState.STATUS_RESOLVED,missing_slots=0,current_designation=None,resolved_at=now,updated_at=now)
    locked.status=Order.STATUS_CANCELLED;locked.canceled_at=now;locked.cancel_reason=reason
    locked.designated_players=None
    locked.save(update_fields=['status','canceled_at','cancel_reason','designated_players']+timer_fields)
    OrderPlayer.objects.filter(pk__in=[m.pk for m in members]).update(status=ORDER_PLAYER_CANCELLED_STATUS,room_join_deadline=None)
    for member in members:
        Player.objects.filter(pk=member.player_id).update(total_orders=Greatest(F('total_orders')-1,0))
    locked.designations.filter(status__in=['pending','accepted']).update(status='cancelled',responded_at=now)
    refund=OfflineRefund.objects.create(order=locked,receipt=locked.dispatch_receipt,amount=locked.dispatch_receipt.received_amount,
        reason=reason,created_by=operator)
    OrderStatusLog.objects.create(order=locked,from_status=before,to_status=locked.status,operator=operator,
        reason=reason+'；线下退款待人工处理，未转账、未退钻')
    order.status,order.canceled_at,order.cancel_reason=locked.status,locked.canceled_at,locked.cancel_reason
    return refund


@transaction.atomic
@order_event_boundary
def expire_one(order_id,now):
    order=Order.objects.select_for_update().get(pk=order_id)
    swap_count=0
    if order.staff_custom_snapshot:
        from apps.orders.custom_roster import swap_operation
        for d in order.designations.select_for_update().filter(status='pending',expires_at__lte=now):
            if swap_operation(d):
                d.status='expired';d.responded_at=now;d.save(update_fields=['status','responded_at']);swap_count+=1
    if order.status!=Order.STATUS_WAITING:return swap_count
    due=order.designations.select_for_update().filter(status='pending',expires_at__lte=now)
    count=due.update(status='expired',responded_at=now)
    if count:cancel_offline_targeted(order,'指定陪玩师未在10分钟内接受服务')
    return count+swap_count


def expire_staff_targeted(order=None,now=None):
    now=now or timezone.now()
    qs=OrderDesignation.objects.filter(order__source='staff',order__fulfillment_mode='targeted',status='pending',expires_at__lte=now)
    if order is not None:qs=qs.filter(order=order)
    return sum(expire_one(pk,now) for pk in sorted(set(qs.values_list('order_id',flat=True))))


@transaction.atomic
def complete_refund(order_no,actor,operation,note):
    order=Order.objects.select_for_update().get(order_no=order_no)
    error=evidence_error(order)
    if error or order.status!=Order.STATUS_CANCELLED:conflict(error or '订单尚未取消')
    refund=OfflineRefund.objects.select_for_update().filter(order=order).first()
    if not refund:conflict('没有可登记的线下退款义务')
    if refund.status!='pending':conflict('已登记完成，请使用原操作号恢复，不可重复登记')
    if refund.amount!=order.dispatch_receipt.received_amount:conflict('退款金额与原实收不一致')
    refund.status='completed';refund.completed_by=actor;refund.completed_at=timezone.now()
    refund.completion_note=note;refund.completion_operation=operation
    refund.save(update_fields=['status','completed_by','completed_at','completion_note','completion_operation'])
    OrderStatusLog.objects.create(order=order,from_status=order.status,to_status=order.status,operator=actor,
        # Full note remains in OfflineRefund and Operation payload/reason. The
        # status log is only a bounded reference, not the sole audit evidence.
        reason=f'客服登记已人工全额退线下款（系统未执行转账）；完整说明见线下退款记录#{refund.pk}，操作号{operation.pk}')
    return refund
