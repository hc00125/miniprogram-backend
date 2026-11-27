from contextlib import ExitStack
import json
import re
import uuid
from django.core.serializers.json import DjangoJSONEncoder
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from .http import ConsoleError
from .models import Operation, OperationEvidence, StaffAccount
from .permissions import display_name, has_console_access, has_permission

ACTION_PERMISSIONS = {
    'players.remove': 'staff_console.remove_players',
    'players.restore': 'staff_console.remove_players',
    'finance.credit_boss':'staff_console.credit_boss',
    'finance.debit_boss':'staff_console.debit_boss',
    'finance.fine_player':'staff_console.fine_player',
    'operations.review_applications':'staff_console.review_applications',
    'operations.review_updates':'staff_console.review_updates',
    'operations.replace_roster':'staff_console.replace_roster',
    'dispatch.create_order':'dispatch.use_console',
    'dispatch.create_custom':'dispatch.use_console',
    'dispatch.create_targeted':'dispatch.use_console',
    'dispatch.cancel_targeted':'dispatch.use_console',
    'dispatch.complete_offline_refund':'dispatch.use_console',
    'dispatch.create_customer':'dispatch.use_console',
    'dispatch.cancel_order':'dispatch.use_console',
    'dispatch.renew_order':'dispatch.use_console',
    'dispatch.adjust_renewal':'staff_console.adjust_renewals',
    'dispatch.adjust_renewal_total':'staff_console.adjust_renewals',
    'dispatch.review_claim':'dispatch.use_console',
    'account.create':'staff_console.manage_accounts',
    'account.permissions':'staff_console.manage_accounts',
    'account.status':'staff_console.manage_accounts',
    'account.reset-password':'staff_console.manage_accounts',
    'account.change-password':'staff_console.access_console',
}

def lock_operation_actor(actor, action, target_type, target_id, payload=None):
    # Caller holds UUID, and opening for gift eligibility callbacks. Lock all
    # User participants ascending, then StaffAccount rows ascending. Account
    # mutations and roster reserve BOTH sides before callback target locks.
    ids={actor.pk}
    renewal_identity = None
    if action == 'dispatch.renew_order':
        from apps.orders.models import Order
        renewal_identity = Order.objects.filter(order_no=target_id).values('boss_user_id','customer_id','customer__user_id').first()
        if renewal_identity:
            ids.update(pk for pk in (renewal_identity['boss_user_id'],renewal_identity['customer__user_id']) if pk is not None)
    if action == 'dispatch.adjust_renewal':
        from apps.orders.models import Order
        child = Order.objects.filter(order_no=target_id).values('id','parent_order_id').first()
        renewal_identity = Order.objects.filter(pk=child['parent_order_id']).values('boss_user_id','customer_id','customer__user_id').first() if child else None
        if renewal_identity:
            renewal_identity.update(root_id=child['parent_order_id'], child_id=child['id'])
            ids.update(pk for pk in (renewal_identity['boss_user_id'],renewal_identity['customer__user_id']) if pk is not None)
    if action == 'dispatch.adjust_renewal_total':
        from apps.orders.models import Order
        renewal_identity = Order.objects.filter(order_no=target_id).values('id','boss_user_id','customer_id','customer__user_id').first()
        if renewal_identity:
            renewal_identity['root_id'] = renewal_identity['id']
            ids.update(pk for pk in (renewal_identity['boss_user_id'],renewal_identity['customer__user_id']) if pk is not None)
    if action in ('account.permissions','account.status','account.reset-password') and target_type=='user' and re.fullmatch(r'[1-9][0-9]*',str(target_id)):
        ids.add(int(target_id))
    if action == 'operations.replace_roster' and isinstance(payload, dict):
        from apps.players.models import Player
        incoming_user_id = Player.objects.filter(pk=payload.get('incoming_player_id')).values_list('user_id', flat=True).first()
        if incoming_user_id is not None:
            ids.add(incoming_user_id)
    if action == 'dispatch.create_targeted' and isinstance(payload, dict):
        # Same ascending User reservation as account-management mutations.
        # The following reads are hints; customer/listing callbacks revalidate
        # their bindings under their own row locks before creating any order.
        from apps.players.models import PlayerServiceListing
        from apps.dispatch.models import Customer
        target_user = PlayerServiceListing.objects.filter(pk=payload.get('listing_id')).values_list('player__user_id', flat=True).first()
        if target_user is not None:
            ids.add(target_user)
        ref = payload.get('customer_ref', '')
        if isinstance(ref, str) and re.fullmatch(r'(user|customer):[1-9][0-9]{0,17}', ref):
            kind, number = ref.split(':')
            boss_user = int(number) if kind == 'user' else Customer.objects.filter(pk=int(number)).values_list('user_id', flat=True).first()
            if boss_user is not None:
                ids.add(boss_user)
    if action == 'dispatch.create_custom' and isinstance(payload,dict):
        from apps.players.models import Player
        from apps.dispatch.models import Customer
        raw_ids=payload.get('target_player_ids',[])
        if isinstance(raw_ids,list) and all(type(pk) is int and 0<pk<=9223372036854775807 for pk in raw_ids):
            ids.update(Player.objects.filter(pk__in=raw_ids).exclude(user_id=None).values_list('user_id',flat=True))
        ref=payload.get('customer_ref','')
        if isinstance(ref,str) and re.fullmatch(r'(user|customer):[1-9][0-9]{0,17}',ref):
            kind,number=ref.split(':')
            uid=int(number) if kind=='user' else Customer.objects.filter(pk=int(number)).values_list('user_id',flat=True).first()
            if uid: ids.add(uid)
    # Roster waits on Order held by legacy completion, whose audit needs an
    # operator FK KEY SHARE. NO KEY UPDATE fences user mutations, not FK reads.
    # Raw User.save can hold User before its gift post-save hook. While this
    # renewal holds opening, never wait for such a User: abort our savepoint
    # and let the real disable writer commit. FK KEY SHARE remains compatible.
    users={u.pk:u for u in get_user_model().objects.select_for_update(no_key=action in ('operations.replace_roster','dispatch.renew_order','dispatch.adjust_renewal','dispatch.adjust_renewal_total','dispatch.create_targeted','dispatch.create_custom','dispatch.cancel_targeted','dispatch.complete_offline_refund'), nowait=action in ('dispatch.renew_order','dispatch.adjust_renewal','dispatch.adjust_renewal_total','dispatch.create_targeted','dispatch.create_custom')).filter(pk__in=ids).order_by('pk')}
    list(StaffAccount.objects.select_for_update(nowait=action in ('dispatch.adjust_renewal','dispatch.adjust_renewal_total')).filter(user_id__in=ids).order_by('user_id'))
    current=users.get(actor.pk)
    if current is not None and action=='dispatch.create_custom': current._custom_user_ids=set(users)
    if current is None or not has_console_access(current):
        raise ConsoleError('permission_denied','工作台访问资格已撤销',403)
    permission=ACTION_PERMISSIONS.get(action)
    if permission and not has_permission(current,permission):
        raise ConsoleError('permission_denied','此操作权限已撤销',403)
    if action in ('dispatch.adjust_renewal','dispatch.adjust_renewal_total') and not has_permission(current,'dispatch.use_console'):
        raise ConsoleError('permission_denied','客服派单访问权限已撤销',403)
    # Preserve non-sensitive custom/core test actions; never infer permission
    # from an unknown financial/account/dispatch/operations namespace.
    if permission is None and action.split('.')[0] in ('finance','operations','dispatch','account'):
        raise ConsoleError('invalid_action','未登记的业务动作',400)
    if action in ('dispatch.renew_order', 'dispatch.adjust_renewal', 'dispatch.adjust_renewal_total'):
        from apps.dispatch.models import Customer
        # Legacy dispatch holds Customer before expired-account restoration
        # takes opening. While holding opening, yield rather than close that
        # cycle; renewal_transaction translates NOWAIT only after rollback.
        customer = Customer.objects.select_for_update(nowait=True, no_key=action in ('dispatch.adjust_renewal','dispatch.adjust_renewal_total')).filter(pk=renewal_identity['customer_id']).first() if renewal_identity else None
        if customer and customer.user_id != renewal_identity['customer__user_id']:
            raise ConsoleError('identity_changed','老板绑定已变化，请重新核实原单',409)
        current._renewal_identity = renewal_identity
        if action in ('dispatch.adjust_renewal','dispatch.adjust_renewal_total') and renewal_identity:
            from .renewal_adjustments import check_customer_readonly
            from apps.accounts.models import ClientProfile
            list(ClientProfile.objects.select_for_update(no_key=True, nowait=True).filter(user_id__in=ids).order_by('pk'))
            check_customer_readonly(Order.objects.get(pk=renewal_identity['root_id']))
    return current

def strict_uuid(value):
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', value):
        raise ConsoleError('invalid_operation_id', '需要标准小写UUID操作号')
    return uuid.UUID(value)

def redact(value):
    if isinstance(value, dict):
        return {k: redact(v) for k,v in value.items() if not any(s in k.lower() for s in ('password','secret','token','credential','hash','private_path'))}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value

def json_value(value):
    return json.loads(json.dumps(value,cls=DjangoJSONEncoder,allow_nan=False))

def execute_operation(*, actor, operation_id, action, target_type, target_id, payload, reason, callback, evidence_ids=(), external_receipt_no='', order_no='', nonblocking_uuid=False):
    operation_id = strict_uuid(operation_id)
    if not isinstance(reason,str) or not reason.strip() or len(reason)>2000:
        raise ConsoleError('invalid_reason', '必须填写原因，最多2000字')
    request = dict(action=action,target_type=target_type,target_id=str(target_id),payload=json_value(payload),reason=reason,evidence_ids=[str(strict_uuid(e)) for e in evidence_ids],external_receipt_no=external_receipt_no,order_no=order_no)
    digest = salted_hmac('staff-console-operation-v1',json.dumps(request,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False),algorithm='sha256').hexdigest()
    with transaction.atomic(), ExitStack() as opening_locks:
        # Global operation UUID lock also serializes attempts from different actors.
        # Collisions only serialize independent operations; never alias their results.
        lock_key = int.from_bytes(operation_id.bytes[:8], 'big', signed=True)
        with connection.cursor() as cursor:
            if nonblocking_uuid:
                # Nested cumulative child operations already hold opening.
                # A legacy UUID holder may be waiting for that opening lock:
                # never invert opening -> UUID into its UUID -> opening edge.
                cursor.execute('SELECT pg_try_advisory_xact_lock(%s)', [lock_key])
                if not cursor.fetchone()[0]:
                    raise ConsoleError('retry_original_operation','子操作号正在处理，请保留原累计操作号查询或原请求重试',409)
            else:
                cursor.execute('SELECT pg_advisory_xact_lock(%s)', [lock_key])
        # These callbacks write gift eligibility. Reserve opening before actor
        # rows too: gift/Admin audits may reference that actor with FK KEY SHARE.
        # Approval shares this edge with roster; other actions keep their locks.
        if action in ('players.remove', 'players.restore', 'operations.replace_roster', 'operations.review_applications', 'dispatch.renew_order', 'dispatch.adjust_renewal', 'dispatch.adjust_renewal_total', 'dispatch.create_targeted', 'dispatch.create_custom'):
            from apps.common.gift_opening import gift_opening_write
            opening_locks.enter_context(gift_opening_write())
        actor = lock_operation_actor(actor, action, target_type, target_id, request['payload'])
        previous = Operation.objects.filter(pk=operation_id).first()
        if previous:
            if previous.actor_id != actor.pk or previous.request_digest != digest:
                raise ConsoleError('operation_conflict', '操作号已用于其他请求', 409)
            if previous.status != 'succeeded':
                raise ConsoleError('operation_incomplete', '原操作尚未成功', 409)
            return previous, True
        from .evidence import validate_evidence, purpose_permission
        evidence = validate_evidence(actor, request['evidence_ids'], purpose_permission(action.split('.')[-1]))
        request['payload'] = redact(request['payload'])
        operation = Operation.objects.create(id=operation_id,actor=actor,actor_name=display_name(actor),request_digest=digest,**request)
        outcome = callback(operation)
        if not isinstance(outcome, dict) or set(outcome) != {'before','after','result'}:
            raise ConsoleError('invalid_callback', '业务结果缺少审计快照', 500)
        operation.before, operation.after, operation.result = (redact(json_value(outcome[k])) for k in ('before','after','result'))
        for record in evidence:
            OperationEvidence.objects.create(operation=operation,evidence=record)
        operation.status = 'succeeded'
        operation.completed_at = timezone.now()
        operation.save()
        return operation, False
