"""Whole-order completion uses the native per-member completion and ledger flow."""
from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError
from .models import Order
from .staff_roster import service_seconds
from .renewals import paid_renewal_orders


def remaining_seconds(order, now=None):
    hours = Decimal(str(order.booked_hours or 0)) + sum(
        (Decimal(str(row.booked_hours or 0)) for row in paid_renewal_orders(order)), Decimal('0'))
    return max(0, int(hours * 3600) - service_seconds(order, now or timezone.now()))


@transaction.atomic
def complete_entire_order(order_no, operator=None, due_only=False):
    # This is the exact callable used by the existing player completion view.
    # AppConfig also publishes a different wrapper under services.complete_order.
    from apps.players.views import complete_order_service
    order = Order.objects.select_for_update().filter(order_no=order_no).first()
    if order is None:
        raise NotFound('订单不存在')
    if order.status == Order.STATUS_COMPLETED:
        return order
    if due_only and (not order.auto_completion_eligible or order.status != Order.STATUS_IN_PROGRESS
                     or order.is_paused or remaining_seconds(order) > 0):
        return order
    if order.status != Order.STATUS_IN_PROGRESS or order.order_type != Order.ORDER_TYPE_NORMAL:
        raise ValidationError({'detail': '订单状态不允许完成'})
    members = list(order.order_players.exclude(status='已完成').select_related('player').order_by('id'))
    if not members:
        raise ValidationError({'detail': '订单没有可完成的成员'})
    for member in members:
        order = complete_order_service(order, member.player, operator)
    return order
