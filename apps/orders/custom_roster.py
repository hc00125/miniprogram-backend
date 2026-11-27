"""Custom targeted roster handoff uses native invitations and segment service.

Until the incoming person accepts, the outgoing member continues service.
The immutable staff Operation is the request witness, not another order table.
"""
from datetime import timedelta
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from .models import Order,OrderDesignation

def targeted_hourly(order):
    return bool(order.staff_custom_snapshot and order.fulfillment_mode=='targeted' and order.staff_custom_snapshot.get('billing_unit')=='hour' and order.package.product_type=='normal')

def swap_operation(designation):
    if not targeted_hourly(designation.order):return None
    from apps.staff_console.models import Operation
    op=Operation.objects.filter(action='operations.replace_roster',status='succeeded',target_type='order',target_id=designation.order.order_no,result__designation_id=designation.pk,result__pending_acceptance=True).first()
    if op and op.payload.get('incoming_player_id')==designation.player_id and op.result.get('outgoing_member_id')==op.payload.get('outgoing_member_id'):
        return op
    return None

def invite(order,outgoing,incoming,operator,reason):
    from apps.dispatch.custom import player_error
    if order.status not in (Order.STATUS_READY_TO_START,Order.STATUS_IN_PROGRESS) or order.order_players.count()!=order.required_players:
        raise ValidationError({'detail':'指定换人须等待原名单全部本人接受；原成员在新成员接受前继续服务'})
    if order.designations.filter(status='pending').exists():raise ValidationError({'detail':'仍有未决指定邀请，请先处理原邀请'})
    if order.designations.filter(player=incoming).exists():raise ValidationError({'detail':'该人员已有本单邀请历史；不能覆盖原邀请，请选择其他真实接替者'})
    error=player_error(incoming,order.staff_custom_snapshot['requires_escort_qualification'])
    if error:raise ValidationError({'detail':error})
    d=OrderDesignation.objects.create(order=order,player=incoming,expires_at=timezone.now()+timedelta(minutes=10))
    return dict(order_no=order.order_no,outgoing_member_id=outgoing.pk,incoming_player_id=incoming.pk,incoming_member_id=None,change_id=None,pending_acceptance=True,designation_id=d.pk,service_segments=[],notice='接替者本人接受前原成员继续服务，未代接受或开打')

def accept(order,player,designation):
    op=swap_operation(designation)
    if not op:return False
    if designation.status!='pending' or designation.expires_at<=timezone.now():raise ValidationError({'detail':'接替邀请已结束，请联系客服核实；未改变原阵容'})
    if order.status not in (Order.STATUS_READY_TO_START,Order.STATUS_IN_PROGRESS):raise ValidationError({'detail':'订单已结束或状态已变化，不能接受换人'})
    from .staff_roster import replace_order_member
    replace_order_member(order_no=order.order_no,outgoing_member_id=op.payload['outgoing_member_id'],incoming_player_id=player.pk,operator=op.actor,reason=op.reason,accepted_designation=designation)
    designation.status='accepted';designation.responded_at=timezone.now();designation.save(update_fields=['status','responded_at'])
    from .designations import sync_designated_players_snapshot
    sync_designated_players_snapshot(order)
    return True
