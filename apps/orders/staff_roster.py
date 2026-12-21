"""Controlled roster changes, no self-cancellation, fines or external I/O.

Staff authentication/idempotency is provided by the later workspace wrapper.
This native service always retains its own business audit in the transaction.
"""
from apps.common.gift_opening import gift_opening_write
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from .models import Order, OrderPlayer
from .staff_roster_models import StaffRosterChange, StaffServiceSegment
from apps.earnings.commission_policy import has_purchase_commission, segment_purchase_sources


def service_seconds(order, now):
    """The existing timer stores paused_duration as whole seconds, not minutes."""
    if not order.timer_started_at:
        if order.status == Order.STATUS_IN_PROGRESS:
            raise ValidationError({'detail': '缺少可信开打计时，不能按抓单时间换算'})
        return 0
    at = order.last_paused_at if order.is_paused else now
    if at is None or at < order.timer_started_at or order.paused_duration < 0:
        raise ValidationError({'detail': '暂停/计时证据异常'})
    elapsed = int((at - order.timer_started_at).total_seconds()) - order.paused_duration
    if elapsed < 0:
        raise ValidationError({'detail': '暂停累计超过可信计时'})
    return elapsed


def bootstrap_segments(order):
    from apps.earnings.settlements import get_commission_rate
    if StaffServiceSegment.objects.filter(order=order).exists():
        return
    if order.order_players.exclude(status='已接单').exists():
        raise ValidationError({'code': 'STAFF_ROSTER_INCOMPLETE_HISTORY', 'detail': '已结束成员缺少可信时段，不能重建历史'})
    for index, member in enumerate(order.order_players.order_by('id')):
        if not has_purchase_commission(member):
            from apps.earnings.models import OrderCommissionOverride
            if not OrderCommissionOverride.objects.filter(order=order).exists():
                raise ValidationError({'code': 'STAFF_ROSTER_MISSING_COMMISSION', 'detail': '原成员缺少成交抽成快照，请人工核对'})
        if order.timer_started_at and member.grab_time > order.timer_started_at:
            raise ValidationError({'code': 'STAFF_ROSTER_LATE_MEMBER', 'detail': '历史补位成员缺少可信起始服务段'})
        StaffServiceSegment.objects.create(order=order, member=member, slot_index=index,
            original_member_id=member.pk, started_at=order.timer_started_at,
            commission_rate=get_commission_rate(order, member), commission_sources_snapshot=segment_purchase_sources(order))


def close_member_segment(order, member, now):
    segment = StaffServiceSegment.objects.filter(order=order, member=member, end_seconds__isnull=True).first()
    if segment:
        seconds = service_seconds(order, now)
        if seconds < segment.start_seconds:
            raise ValidationError({'detail': '可信计时发生倒退'})
        segment.end_seconds = seconds
        segment.ended_at = now
        segment.save(update_fields=['end_seconds', 'ended_at'])


@gift_opening_write()
def replace_order_member(*, order_no, outgoing_member_id, incoming_player_id, operator, reason, accepted_designation=None):
    reason = (reason or '').strip()
    if not reason or len(reason) > 300 or not operator or not operator.pk:
        raise ValidationError({'detail': '必须填写原因并记录真实操作者'})
    from apps.players.models import Player
    from django.contrib.auth import get_user_model
    incoming_user_id = Player.objects.filter(pk=incoming_player_id).values_list('user_id', flat=True).first()
    # Include the operator FK participant and match gift authorization's PK
    # order. The HTTP wrapper reserves this same set before its actor locks.
    user_ids = {pk for pk in (operator.pk, incoming_user_id) if pk is not None}
    # NO KEY UPDATE still fences account writes, but permits legacy completion
    # audits' operator FK KEY SHARE while we wait for their Order lock.
    users = {u.pk: u for u in get_user_model().objects.select_for_update(no_key=True).filter(pk__in=user_ids).order_by('pk')}
    user = users.get(incoming_user_id)
    order = Order.objects.select_for_update().get(order_no=order_no)
    if order.status not in {Order.STATUS_WAITING, Order.STATUS_PENDING_PAYMENT, Order.STATUS_READY_TO_START, Order.STATUS_IN_PROGRESS}:
        raise ValidationError({'detail': '已完成或取消订单不能换人'})
    if order.surcharge_guarded or order.surcharges.exists():
        raise ValidationError({'code': 'STAFF_ROSTER_SURCHARGE_UNSUPPORTED', 'detail': '含加价订单的分段收益尚未验证，请人工处理'})
    from .custom_roster import targeted_hourly
    custom_targeted=targeted_hourly(order)
    if not custom_targeted and (order.designations.exists() or order.designated_players):
        raise ValidationError({'code': 'STAFF_ROSTER_DESIGNATION_UNSUPPORTED', 'detail': '具体指定邀请及身份投影须人工核对，暂不支持本流程'})
    if order.fulfillment_mode == Order.FULFILLMENT_MODE_TARGETED and not custom_targeted:
        raise ValidationError({'code': 'STAFF_ROSTER_TARGETED_UNSUPPORTED', 'detail': '指定陪玩商品身份权益须人工核对，暂不支持本流程'})
    if order.package.product_type != order.package.PRODUCT_TYPE_NORMAL:
        raise ValidationError({'code': 'STAFF_ROSTER_SPECIAL_PRODUCT', 'detail': '特殊商品尚无可信分段服务规则'})
    if order.commission_policy not in ('standard25-mini16-v1', 'product-spec-v1'):
        raise ValidationError({'code': 'STAFF_ROSTER_LEGACY_COMMISSION', 'detail': '历史抽成证据不足，请人工核对'})
    from .cancellation_models import PlayerCancellationRecord, OrderReplacementState
    if PlayerCancellationRecord.objects.filter(order=order).exists() or OrderReplacementState.objects.filter(order=order).exists():
        raise ValidationError({'code': 'STAFF_ROSTER_LEGACY_REPLACEMENT', 'detail': '历史补位没有可信服务区间，请人工核对'})
    outgoing = OrderPlayer.objects.filter(order=order, pk=outgoing_member_id).first()
    if not outgoing:
        raise ValidationError({'code': 'STAFF_ROSTER_CONFLICT', 'detail': '当前成员已变化，请刷新阵容'})
    if outgoing.status == '已完成':
        raise ValidationError({'code': 'STAFF_ROSTER_SLOT_COMPLETED', 'detail': '该名额已完成服务，不能再次换人'})
    from apps.staff_console.player_compat import ensure_new_business
    from apps.accounts.models import ClientProfile
    from apps.accounts.access import ensure_account_operational
    # Opening is already held before User/Order; reserve Profile before Player
    # to match restriction administration and preserve the fresh account gate.
    if user is not None:
        profile = ClientProfile.objects.select_for_update().filter(user_id=user.pk).first()
        user._state.fields_cache['client_profile'] = profile
    incoming = ensure_new_business([incoming_player_id])[0]
    if incoming.user_id != incoming_user_id:
        raise ValidationError({'detail': '接替者关联账号已变化，请重新选择'})
    if user is not None:
        if not user.is_active:
            raise ValidationError({'detail': '接替者账号已停用'})
        ensure_account_operational(user)
    if incoming.status != incoming.STATUS_APPROVED or not incoming.can_accept_orders or not incoming.is_online:
        raise ValidationError({'detail': '接替者未通过审核、离线或禁止接单'})
    if outgoing.designated_type_id:
        from apps.catalog.models import PlayerType
        required = PlayerType.objects.filter(pk=outgoing.designated_type_id).first()
        if not required or not incoming.player_type or incoming.player_type.priority < required.priority:
            raise ValidationError({'detail': '接替者不满足原名额最低等级'})
    from .discipline import ensure_player_can_accept
    ensure_player_can_accept(incoming)
    from .designations import ACTIVE_PLAYER_ORDER_STATUSES
    if OrderPlayer.objects.filter(player=incoming, order__order_type=Order.ORDER_TYPE_NORMAL,
            order__status__in=ACTIVE_PLAYER_ORDER_STATUSES).exclude(order=order).exists():
        raise ValidationError({'detail': '接替者已有进行中的订单'})
    if order.order_players.filter(player=incoming).exists():
        raise ValidationError({'detail': '接替者已在当前阵容中'})
    if custom_targeted:
        from .custom_roster import invite,swap_operation
        if accepted_designation is None:return invite(order,outgoing,incoming,operator,reason)
        witness=swap_operation(accepted_designation)
        if not witness or witness.payload.get('outgoing_member_id')!=outgoing.pk or accepted_designation.player_id!=incoming.pk:
            raise ValidationError({'detail':'缺少一致的客服换人操作与本人邀请'})
        if not incoming.can_be_designated:raise ValidationError({'detail':'接替者指定权限已撤销'})
        order.designations.filter(player_id=outgoing.player_id,status='accepted').update(status='cancelled',responded_at=timezone.now())
    now = timezone.now()
    seconds = service_seconds(order, now)
    bootstrap_segments(order)
    previous = StaffServiceSegment.objects.get(member=outgoing)
    close_member_segment(order, outgoing, now)
    outgoing.is_active = False
    outgoing.save(update_fields=['is_active'])
    member = OrderPlayer.objects.create(order=order, player=incoming,
        is_designated=outgoing.is_designated, designated_type_id=outgoing.designated_type_id)
    from apps.earnings.settlements import get_commission_rate
    StaffServiceSegment.objects.create(order=order, member=member, slot_index=previous.slot_index,
        original_member_id=previous.original_member_id, start_seconds=seconds, started_at=now if order.timer_started_at else None,
        commission_rate=get_commission_rate(order, member), commission_sources_snapshot=segment_purchase_sources(order))
    change = StaffRosterChange.objects.create(order=order, outgoing=outgoing, incoming=member,
        operator=operator, operator_name=operator.get_full_name() or operator.username,
        reason=reason, effective_at=now, effective_seconds=seconds,
        timer_snapshot={'timer_started_at': order.timer_started_at.isoformat() if order.timer_started_at else None,
            'paused_duration_seconds': order.paused_duration, 'is_paused': order.is_paused,
            'last_paused_at': order.last_paused_at.isoformat() if order.last_paused_at else None})
    segments = [{'id': s.pk, 'member_id': s.member_id, 'player_id': s.member.player_id,
        'slot_index': s.slot_index, 'original_member_id': s.original_member_id,
        'start_seconds': s.start_seconds, 'end_seconds': s.end_seconds,
        'started_at': s.started_at.isoformat() if s.started_at else None,
        'ended_at': s.ended_at.isoformat() if s.ended_at else None,
        'commission_rate': str(s.commission_rate)}
        for s in StaffServiceSegment.objects.filter(order=order).select_related('member').order_by('slot_index', 'id')]
    return {'order_no': order.order_no, 'outgoing_member_id': outgoing.pk,
        'incoming_member_id': member.pk, 'change_id': change.pk, 'effective_seconds': seconds,
        'service_segments': segments}


def register_native_join(order, member):
    """Fill an originally vacant public slot before service, after a staff swap."""
    if not order.staff_roster_changes.exists():
        return
    if order.timer_started_at:
        raise ValidationError({'detail': '已开打名额不能用无服务段的普通补位替代客服换人'})
    used = set(StaffServiceSegment.objects.filter(order=order).values_list('slot_index', flat=True))
    vacant = [index for index in range(order.required_players) if index not in used]
    if not vacant:
        raise ValidationError({'detail': '原名额已占满，不能扩充历史阵容'})
    from apps.earnings.settlements import get_commission_rate
    StaffServiceSegment.objects.create(order=order, member=member, slot_index=vacant[0],
        original_member_id=member.pk, commission_rate=get_commission_rate(order, member), commission_sources_snapshot=segment_purchase_sources(order))
