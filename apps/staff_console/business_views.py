from .player_compat import available_players, is_archived
"""Staff-only business adapters; shared legacy business modules stay unchanged."""
from django.core.paginator import Paginator
from apps.players.models import Player
from apps.earnings.commission_policy import has_purchase_commission
from .http import api_endpoint, ok, body, ConsoleError
from .audit import execute_operation as core_execute_operation
from .permissions import has_permission


def execute_operation(*,actor,action,callback,**kwargs):
    """Delegate A's actual UUID/audit service, retaining its lock through replay
    permission validation. Does not replace audit semantics or business callback.
    """
    from django.db import transaction
    permissions = {
        'operations.review_applications':'staff_console.review_applications',
        'operations.review_updates':'staff_console.review_updates',
        'operations.replace_roster':'staff_console.replace_roster',
        'dispatch.create_order':'dispatch.use_console',
        'dispatch.create_customer':'dispatch.use_console',
        'dispatch.cancel_order':'dispatch.use_console',
        'dispatch.review_claim':'dispatch.use_console',
    }
    permission = permissions.get(action)
    if permission is None:
        raise ConsoleError('invalid_action','未定义业务动作',400)
    with transaction.atomic():
        operation,replayed = core_execute_operation(actor=actor,action=action,callback=callback,**kwargs)
        # Core returns replay without calling the callback. Recheck it too while
        # the outer transaction still owns A's UUID advisory lock.
        locked_permission(actor,permission)
        return operation,replayed


def business_endpoint(permission, methods):
    # Local compatibility until F's v1.1 core guard is integrated; harmless
    # double-check afterwards, without modifying the inherited A foundation.
    from functools import wraps
    import re
    def decorate(function):
        @api_endpoint(permission,methods)
        @wraps(function)
        def guarded(request,*args,**kwargs):
            if request.method not in ('GET','HEAD','OPTIONS','TRACE'):
                actor = request.headers.get('X-Staff-Actor','')
                if not re.fullmatch(r'[1-9][0-9]{0,18}',actor):
                    raise ConsoleError('invalid_actor','需要当前账号ID请求头',400)
                if actor != str(request.user.pk):
                    raise ConsoleError('identity_changed','登录账号已变化，请重新确认',409)
            return function(request,*args,**kwargs)
        return guarded
    return decorate


def dispatch_endpoint(methods):
    # Keep the old API body/status DTO, while using real console auth and CSRF.
    from functools import wraps
    from django.http import JsonResponse
    def decorate(function):
        @wraps(function)
        def call(request,*args,**kwargs):
            from rest_framework.exceptions import APIException
            try:
                return function(request,*args,**kwargs)
            except APIException as exc:
                payload = exc.detail if isinstance(exc.detail,dict) else {'detail':exc.detail}
                return JsonResponse(payload,status=exc.status_code)
        guarded = business_endpoint('dispatch.use_console', methods)(call)
        @wraps(guarded)
        def legacy(request,*args,**kwargs):
            response = guarded(request,*args,**kwargs)
            if response.status_code >= 400 and response.get('Content-Type','').startswith('application/json'):
                import json
                data = json.loads(response.content)
                if data.get('ok') is False:
                    error = data['error']
                    response = JsonResponse({'detail':error['message'],'code':error['code']},status=response.status_code)
                    response['Cache-Control'] = 'private, no-store'
            return response
        return legacy
    return decorate


def dispatch_actor(actor):
    # Legacy service checks User.has_perm, but StaffAccount stores independent
    # permissions. Translate ONLY dispatch.use_console on an in-memory User copy;
    # never persist legacy grants or replace the real actor PK/FK/history.
    import copy
    if not has_permission(actor,'dispatch.use_console'):
        raise ConsoleError('permission_denied','无客服派单权限',403)
    adapted = copy.copy(actor)
    original = actor.has_perm
    adapted.has_perm = lambda name, obj=None: has_permission(actor,name) if name == 'dispatch.use_console' else original(name,obj)
    return adapted


def legacy_operation_id(raw, action, target, actor):
    import uuid
    from apps.dispatch.services import digest
    # Existing APIs lacked UUID. Preserve their DTO/native idempotency; identical
    # old requests derive a stable UUID. New callers can pass operation_id.
    return raw.pop('operation_id',str(uuid.uuid5(uuid.NAMESPACE_URL,
        'staff-console:'+action+':'+str(target)+':'+str(actor.pk)+':'+digest(raw))))


@dispatch_endpoint(['POST'])
def dispatch_complete(request, order_no):
    from django.db import transaction
    from django.http import JsonResponse
    from apps.orders.completion import complete_entire_order
    from apps.dispatch.views import order_data, order_query
    with transaction.atomic():
        locked_permission(request.user, 'dispatch.use_console')
        order = complete_entire_order(order_no, operator=request.user)
    return JsonResponse(order_data(order_query().get(pk=order.pk), detail=True))


@dispatch_endpoint(['POST'])
def dispatch_cancel(request,order_no):
    from django.http import JsonResponse
    from apps.dispatch.serializers import CancelInput
    from apps.dispatch.cancellations import cancel_dispatch
    from apps.dispatch.views import order_data,order_query
    raw = body(request)
    operation_id = legacy_operation_id(raw,'dispatch.cancel_order',order_no,request.user)
    serializer = CancelInput(data=raw); serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    def callback(operation):
        locked_permission(request.user,'dispatch.use_console')
        before_order = order_query().select_for_update(of=('self',)).filter(order_no=order_no).first()
        before = order_data(before_order,detail=True) if before_order else {}
        order = cancel_dispatch(order_no,data,dispatch_actor(request.user))
        result = order_data(order_query().get(pk=order.pk),detail=True)
        return {'before':before,'after':result,'result':{'body':result,'operation_id':str(operation.pk)}}
    operation,_ = execute_operation(actor=request.user,operation_id=operation_id,
        action='dispatch.cancel_order',target_type='order',target_id=order_no,payload=data,
        reason=data['reason'],order_no=order_no,callback=callback)
    return JsonResponse(operation.result['body'])


@dispatch_endpoint(['GET'])
def dispatch_claims(request):
    import inspect
    from apps.dispatch.views import claims
    return inspect.unwrap(claims)(request)


@dispatch_endpoint(['POST'])
def dispatch_review_claim(request,pk):
    from django.http import JsonResponse
    from apps.dispatch.claims import ReviewInput,review_claim,claim_data
    from apps.dispatch.models import HistoryClaim
    raw = body(request)
    operation_id = legacy_operation_id(raw,'dispatch.review_claim',pk,request.user)
    serializer = ReviewInput(data=raw); serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    def callback(operation):
        locked_permission(request.user,'dispatch.use_console')
        item = HistoryClaim.objects.filter(pk=pk).first()
        before = claim_data(item) if item else {}
        item = review_claim(pk,data,dispatch_actor(request.user))
        result = claim_data(item)
        return {'before':before,'after':dict(result,reviewed_by=item.reviewed_by_id,review_note=item.review_note),
                'result':{'body':result,'operation_id':str(operation.pk)}}
    operation,_ = execute_operation(actor=request.user,operation_id=operation_id,
        action='dispatch.review_claim',target_type='history_claim',target_id=pk,payload=data,
        reason=data['note'],callback=callback)
    return JsonResponse(operation.result['body'])


@dispatch_endpoint(['GET'])
def dispatch_catalog(request):
    import inspect
    from apps.dispatch.views import catalog
    return inspect.unwrap(catalog)(request)


@dispatch_endpoint(['GET'])
def dispatch_order_detail(request,order_no):
    from django.http import JsonResponse
    from apps.dispatch.views import order_query, order_data
    from apps.dispatch.renewals import detail_fields
    order = order_query().filter(order_no=order_no).first()
    if order is None:
        raise ConsoleError('not_found','订单不存在',404)
    result = dict(order_data(order,detail=True),**detail_fields(order,request.user))
    if order.status == order.STATUS_IN_PROGRESS and order.timer_started_at and order.order_type == order.ORDER_TYPE_NORMAL:
        from apps.orders.completion import remaining_seconds
        result['countdown'] = {'remaining_seconds': remaining_seconds(order),
                               'paused': order.is_paused,
                               'automatic': order.auto_completion_eligible}
    return JsonResponse(result)


@dispatch_endpoint(['GET','POST'])
def dispatch_customers(request):
    import inspect
    import uuid
    from django.http import JsonResponse
    from apps.dispatch.views import customers, customer_data
    from apps.dispatch.models import Customer
    from apps.dispatch.serializers import CustomerInput
    if request.method == 'GET':
        return inspect.unwrap(customers)(request)
    data = body(request)
    operation_id = data.pop('operation_id',str(uuid.uuid4()))
    serializer = CustomerInput(data=data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    def callback(operation):
        locked_permission(request.user,'dispatch.use_console')
        # Exact original endpoint ORM creation, inside unified audit transaction.
        customer = Customer.objects.create(created_by=request.user,**values)
        result = customer_data(customer)
        return {'before':{},'after':dict(result,created_by=customer.created_by_id),
                'result':{'body':result,'operation_id':str(operation.pk)}}
    operation,replayed = execute_operation(actor=request.user,operation_id=operation_id,
        action='dispatch.create_customer',target_type='dispatch_customer',target_id='',
        payload=values,reason=values.get('note') or '客服创建客户档案',callback=callback)
    return JsonResponse(operation.result['body'],status=200 if replayed else 201)


@dispatch_endpoint(['POST'])
def dispatch_quote(request):
    from django.http import JsonResponse
    from apps.dispatch.serializers import QuoteInput
    from apps.dispatch.views import body as dispatch_body
    from apps.dispatch.services import quote
    return JsonResponse(quote(dispatch_body(request,QuoteInput),dispatch_actor(request.user)))


@dispatch_endpoint(['GET','POST'])
def dispatch_orders(request):
    from django.http import JsonResponse
    from apps.dispatch.views import order_list
    if request.method == 'GET':
        return order_list(request)
    from apps.dispatch.serializers import OrderInput
    from apps.dispatch.models import DispatchReceipt
    from apps.dispatch.services import create_dispatch
    from .audit import strict_uuid
    raw = body(request)
    key = strict_uuid(raw.get('request_key'))
    operation_id = strict_uuid(raw.pop('operation_id',str(key)))
    if operation_id != key:
        raise ConsoleError('operation_conflict','派单操作号必须使用原提交号',409)
    serializer = OrderInput(data=raw)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    def callback(operation):
        locked_permission(request.user,'dispatch.use_console')
        existing = DispatchReceipt.objects.filter(request_key=key).first()
        before = {'order_no':existing.order.order_no if existing else None}
        order, created = create_dispatch(data,dispatch_actor(request.user))
        receipt = DispatchReceipt.objects.get(request_key=key)
        response = {'order_no':order.order_no,'status':order.status}
        return {'before':before,'after':{'order_no':order.order_no,'order_id':order.pk,
            'created_by':order.created_by_id,'receipt_id':receipt.pk,'receipt_created_by':receipt.created_by_id,
            'received_amount':str(receipt.received_amount),'receipt_note':receipt.receipt_note,
            'payment_method':order.payment_method},
            'result':{'body':response,'status':201 if created else 200,'operation_id':str(operation.pk)}}
    operation,replayed = execute_operation(actor=request.user,operation_id=operation_id,
        action='dispatch.create_order',target_type='dispatch_submission',target_id=str(key),
        payload=data,reason=data['receipt_note'],callback=callback)
    return JsonResponse(operation.result['body'],status=200 if replayed else operation.result['status'])


@dispatch_endpoint(['GET'])
def dispatch_submission(request,key):
    import inspect
    from apps.dispatch.views import submission
    return inspect.unwrap(submission)(request,key)


def locked_permission(actor, permission):
    # Lock in the same order as the v1.1 audit owner: User then StaffAccount.
    # The decorator was evaluated before potentially waiting for the UUID lock.
    from django.contrib.auth import get_user_model
    from .models import StaffAccount
    # Do not upgrade roster's NO KEY UPDATE reservation: completion audits
    # must retain FK KEY SHARE compatibility while roster waits for Order.
    get_user_model().objects.select_for_update(no_key=permission == 'staff_console.replace_roster').get(pk=actor.pk)
    list(StaffAccount.objects.select_for_update().filter(user_id=actor.pk))
    if not has_permission(actor, permission):
        raise ConsoleError('permission_denied','操作权限已撤销',403)


def strict_input(request, fields):
    data = body(request)
    if set(data) != set(fields):
        raise ConsoleError('invalid_request','请求字段不符合要求')
    return data


def reason_value(data):
    value = data.get('reason')
    if not isinstance(value,str) or not value.strip() or len(value) > 300:
        raise ConsoleError('invalid_reason','必须填写原因，最多300字')
    return value


def positive_id(value):
    if type(value) is not int or not 1 <= value <= 9223372036854775807:
        raise ConsoleError('invalid_request','对象ID不正确')
    return value


def paginated(request, queryset, serializer):
    page = Paginator(queryset, 25).get_page(request.GET.get('page', '1'))
    return {'results':[serializer(row) for row in page], 'page':page.number,
            'pages':page.paginator.num_pages, 'count':page.paginator.count}


@business_endpoint('staff_console.replace_roster', ['GET'])
def players(request):
    qs = available_players().select_related('player_type').order_by('id')
    text = request.GET.get('q', '').strip()[:100]
    if text:
        qs = qs.filter(name__icontains=text)
    return ok(paginated(request, qs, lambda p: {'id':p.pk,'name':p.name,
        'type_name':p.player_type.name if p.player_type_id else '', 'status':p.status}))


@business_endpoint('staff_console.review_applications', ['GET'])
def applications(request):
    from apps.players.models import PlayerApplication
    from apps.players.admin import PlayerApplicationAdmin
    qs = PlayerApplication.objects.filter(status=PlayerApplication.STATUS_PENDING).select_related('player_type').order_by('id')
    return ok(paginated(request,qs,lambda a: {'id':a.pk,'name':a.name,'status':a.status,
        'type_name':a.player_type.name if a.player_type_id else '',
        'masked_real_name':PlayerApplicationAdmin.masked_real_name(None,a),
        'bio':a.bio,'audio_intro_url':a.audio_intro_url,'audio_intro_title':a.audio_intro_title,
        'submitted_at':a.submitted_at.isoformat()}))


@business_endpoint('staff_console.review_updates', ['GET'])
def profile_updates(request):
    from apps.players.models import PlayerProfileUpdateRequest
    qs = PlayerProfileUpdateRequest.objects.filter(status=PlayerProfileUpdateRequest.STATUS_PENDING).select_related('player').order_by('id')
    return ok(paginated(request,qs,lambda a: {'id':a.pk,'player_id':a.player_id,'name':a.player.name,
        'status':a.status,'bio':a.bio,'audio_intro_url':a.audio_intro_url,
        'audio_intro_title':a.audio_intro_title,'submitted_at':a.submitted_at.isoformat()}))


def review_input(request):
    data = strict_input(request, ('operation_id','decision','reason'))
    reason_value(data)
    if data['decision'] not in ('approve','reject'):
        raise ConsoleError('invalid_request','审核决定不正确')
    return data


def profile_snapshot(update):
    return {'id':update.pk, 'player_id':update.player_id,'status':update.status,
        'reviewed_by':update.reviewed_by_id,'reviewed_at':update.reviewed_at.isoformat() if update.reviewed_at else None,
        'reject_reason':update.reject_reason,
        'profile':{'bio':update.player.bio,'audio_intro_url':update.player.audio_intro_url,
                   'audio_intro_title':update.player.audio_intro_title}}


@business_endpoint('staff_console.review_updates', ['POST'])
def review_profile_update(request, pk):
    from django.utils import timezone
    from apps.players.models import PlayerProfileUpdateRequest
    from apps.players.admin import PlayerProfileUpdateRequestAdmin
    from apps.common.media_security import ensure_media_publishable
    data = review_input(request)
    def callback(operation):
        locked_permission(request.user, 'staff_console.review_updates')
        update = PlayerProfileUpdateRequest.objects.select_for_update().filter(pk=pk).first()
        if update is None:
            raise ConsoleError('not_found','资料申请不存在',404)
        if update.status != update.STATUS_PENDING:
            raise ConsoleError('already_reviewed','申请已审核，不可覆盖',409)
        player = Player.objects.select_for_update().get(pk=update.player_id)
        if is_archived(player) or player.status != Player.STATUS_APPROVED:
            raise ConsoleError('ineligible_player','陪玩已移除或未通过审核',409)
        update.player = player
        before = profile_snapshot(update)
        if data['decision'] == 'approve':
            ensure_media_publishable(user=player.user,media_url=update.audio_intro_url)
            # Exact existing Admin field whitelist and model save/signals.
            PlayerProfileUpdateRequestAdmin.apply_update(None, update, request.user)
        else:
            update.status = update.STATUS_REJECTED
            update.reject_reason = data['reason']
            update.reviewed_by = request.user
            update.reviewed_at = timezone.now()
            update.save(update_fields=['status','reject_reason','reviewed_by','reviewed_at'])
        after = profile_snapshot(update)
        return {'before':before,'after':after,'result':dict(after,review_reason=data['reason'],operation_id=str(operation.pk))}
    operation, replayed = execute_operation(actor=request.user,operation_id=data['operation_id'],
        action='operations.review_updates',target_type='player_profile_update',target_id=pk,
        payload=data,reason=data['reason'],callback=callback)
    return ok(dict(operation.result,replayed=replayed))


def application_snapshot(app):
    return {'id':app.pk,'status':app.status, 'reviewed_by':app.reviewed_by_id,
        'reviewed_at':app.reviewed_at.isoformat() if app.reviewed_at else None,
        'review_reason':app.remark, 'reject_reason':app.reject_reason,
        'player_id':Player.objects.filter(user_id=app.user_id).values_list('id',flat=True).first()}


@business_endpoint('staff_console.review_applications', ['POST'])
def review_application(request, pk):
    from apps.players.models import PlayerApplication
    from apps.players.approval import approve_player_application
    data = review_input(request)
    def callback(operation):
        locked_permission(request.user, 'staff_console.review_applications')
        app = PlayerApplication.objects.select_for_update().filter(pk=pk).first()
        if app is None:
            raise ConsoleError('not_found','申请不存在',404)
        if app.status != app.STATUS_PENDING:
            raise ConsoleError('already_reviewed','申请已审核，不可覆盖',409)
        before = application_snapshot(app)
        if data['decision'] == 'approve':
            from django.contrib.auth import get_user_model
            applicant = get_user_model().objects.select_for_update().get(pk=app.user_id)
            if not applicant.is_active:
                raise ConsoleError('ineligible_applicant','申请账号已停用',409)
            if app.player_type_id:
                from apps.catalog.models import PlayerType
                kind = PlayerType.objects.select_for_update().get(pk=app.player_type_id)
                if not kind.is_active:
                    raise ConsoleError('ineligible_type','申请陪玩类型已停用',409)
            _, app = approve_player_application(app.pk, request.user, remark=data['reason'])
        else:
            # Minimal extraction of original Admin rejection, adding row lock/reason.
            from django.utils import timezone
            from apps.accounts.models import ClientProfile
            app.status = app.STATUS_REJECTED
            app.reject_reason = data['reason']
            app.remark = data['reason']
            app.reviewed_by = request.user
            app.reviewed_at = timezone.now()
            app.save(update_fields=['status','reject_reason','remark','reviewed_by','reviewed_at'])
            ClientProfile.objects.filter(user_id=app.user_id).update(
                player_status=ClientProfile.PLAYER_STATUS_REJECTED, updated_at=app.reviewed_at)
        after = application_snapshot(app)
        return {'before':before,'after':after,'result':dict(after,operation_id=str(operation.pk))}
    operation, replayed = execute_operation(actor=request.user,operation_id=data['operation_id'],
        action='operations.review_applications',target_type='player_application',target_id=pk,
        payload=data,reason=data['reason'],callback=callback)
    return ok(dict(operation.result,replayed=replayed))


@business_endpoint('staff_console.replace_roster', ['POST'])
def replace(request, order_no):
    from apps.orders.models import Order
    from apps.orders.staff_roster import replace_order_member
    data = strict_input(request, ('operation_id','outgoing_member_id','incoming_player_id','reason'))
    reason = reason_value(data)
    positive_id(data['outgoing_member_id']); positive_id(data['incoming_player_id'])
    def callback(operation):
        locked_permission(request.user, 'staff_console.replace_roster')
        order = Order.objects.select_for_update().filter(order_no=order_no).first()
        if order is None:
            raise ConsoleError('not_found','订单不存在',404)
        before = roster_snapshot(order)
        result = replace_order_member(order_no=order_no, outgoing_member_id=data['outgoing_member_id'],
            incoming_player_id=data['incoming_player_id'], operator=request.user, reason=reason)
        result['operation_id'] = str(operation.pk)
        return {'before':before,'after':roster_snapshot(order),'result':result}
    operation, replayed = execute_operation(actor=request.user, operation_id=data['operation_id'],
        action='operations.replace_roster', target_type='order', target_id=order_no,
        payload=data, reason=reason, order_no=order_no, callback=callback)
    return ok(dict(operation.result, replayed=replayed))


def roster_block_reason(order):
    """Read-only projection of C's order/history gate; never probes by writing."""
    from django.utils import timezone
    from apps.orders.models import Order
    from apps.orders.staff_roster import service_seconds
    from apps.orders.staff_roster_models import StaffServiceSegment
    from apps.orders.cancellation_models import PlayerCancellationRecord, OrderReplacementState
    from apps.earnings.models import OrderCommissionOverride
    from rest_framework.exceptions import ValidationError
    if order.status not in {Order.STATUS_WAITING, Order.STATUS_PENDING_PAYMENT, Order.STATUS_READY_TO_START, Order.STATUS_IN_PROGRESS}:
        return '已完成或取消订单不能换人'
    if order.surcharge_guarded or order.surcharges.exists():
        return '含加价订单的分段收益尚未验证，请人工处理'
    from apps.orders.custom_roster import targeted_hourly
    if not targeted_hourly(order) and (order.designations.exists() or order.designated_players or order.fulfillment_mode == Order.FULFILLMENT_MODE_TARGETED):
        return '具体指定/指定陪玩商品身份权益须人工核对'
    if order.package.product_type != order.package.PRODUCT_TYPE_NORMAL:
        return '特殊商品尚无可信分段服务规则'
    if order.commission_policy not in ('standard25-mini16-v1', 'product-spec-v1'):
        return '历史抽成证据不足，请人工核对'
    if PlayerCancellationRecord.objects.filter(order=order).exists() or OrderReplacementState.objects.filter(order=order).exists():
        return '历史补位没有可信服务区间，请人工核对'
    members = list(order.order_players.all())
    if not members or not any(m.status != '已完成' for m in members):
        return '没有可更换的活动服务名额'
    try:
        seconds = service_seconds(order, timezone.now())
    except ValidationError as exc:
        return str(exc.detail)
    segments = list(StaffServiceSegment.objects.filter(order=order))
    if not segments:
        if any(m.status != '已接单' for m in members):
            return '已结束成员缺少可信时段，不能重建历史'
        if not OrderCommissionOverride.objects.filter(order=order).exists() and any(not has_purchase_commission(m) for m in members):
            return '原成员缺少成交抽成快照，请人工核对'
        if order.timer_started_at and any(m.grab_time > order.timer_started_at for m in members):
            return '历史补位成员缺少可信起始服务段'
    else:
        by_member = {s.member_id:s for s in segments}
        for member in members:
            if member.status == '已完成':
                continue
            segment = by_member.get(member.pk)
            if not segment or segment.end_seconds is not None or segment.start_seconds > seconds:
                return '当前名额缺少可信服务段或计时倒退'
    return ''


def roster_snapshot(order):
    from apps.orders.staff_roster_models import StaffServiceSegment
    return {'players':[{'member_id':m.pk, 'player_id':m.player_id, 'name':m.player.name,
        'type_name':m.player.player_type.name if m.player.player_type_id else ''}
        for m in order.order_players.select_related('player__player_type').order_by('id')],
        'service_segments':[{'id':s.pk, 'member_id':s.member_id, 'player_id':s.member.player_id,
            'slot_index':s.slot_index, 'original_member_id':s.original_member_id,
            'start_seconds':s.start_seconds, 'end_seconds':s.end_seconds,
            'started_at':s.started_at.isoformat() if s.started_at else None,
            'ended_at':s.ended_at.isoformat() if s.ended_at else None, 'commission_rate':str(s.commission_rate)}
            for s in StaffServiceSegment.objects.filter(order=order).select_related('member').order_by('slot_index','id')]}


@business_endpoint('staff_console.replace_roster', ['GET'])
def order_detail(request, order_no):
    from apps.orders.models import Order
    from .http import ConsoleError
    order = Order.objects.select_related('package').filter(order_no=order_no).first()
    if order is None:
        raise ConsoleError('not_found','订单不存在',404)
    blocked = roster_block_reason(order)
    return ok(dict(id=order.pk, order_no=order.order_no, status=order.status,
        required_players=order.required_players, can_replace=not bool(blocked), blocked_reason=blocked,
        **roster_snapshot(order)))
