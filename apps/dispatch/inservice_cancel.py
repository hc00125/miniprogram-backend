"""Stop a staff order's existing service clock without rewriting its history."""
from rest_framework.exceptions import ValidationError
from apps.orders.models import OrderStatusLog
from apps.orders.staff_roster import close_member_segment, service_seconds


def stop_inservice(order, members, now, operator=None):
    seconds = service_seconds(order, now)
    for member in members:
        if member.status == '已完成':
            OrderStatusLog.objects.create(
                order=order, from_status=order.status, to_status=order.status,
                operator=operator,
                reason=f'成员#{member.pk}（陪玩#{member.player_id}）取消前已完成')
        close_member_segment(order, member, now)
    if order.is_paused:
        if order.last_paused_at > now:
            raise ValidationError({'detail': '暂停/计时证据异常'})
        order.paused_duration = (order.paused_duration or 0) + int((now - order.last_paused_at).total_seconds())
    order.is_paused = False
    order.last_paused_at = None
    order.end_time = now
    order.duration_minutes = (seconds + 59) // 60
    return ['end_time', 'duration_minutes', 'is_paused', 'last_paused_at', 'paused_duration']
