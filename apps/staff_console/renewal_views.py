"""Session/CSRF staff adapter. All writes use the existing durable audit."""
from django.http import JsonResponse
from .business_views import dispatch_endpoint
from .http import body, ConsoleError
from .audit import execute_operation, strict_uuid
from apps.dispatch.renewals import find_root, quote, confirm
from contextlib import contextmanager
from django.db import connection, transaction, DatabaseError


@contextmanager
def renewal_transaction():
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('lock_timeout')")
                previous = cursor.fetchone()[0]
                cursor.execute("SELECT set_config('lock_timeout','2000ms',true)")
            yield
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('lock_timeout',%s,true)",[previous])
    except DatabaseError as exc:
        cause = exc.__cause__
        if getattr(cause,'pgcode',None) in ('55P03','40P01') or getattr(cause,'sqlstate',None) in ('55P03','40P01'):
            raise ConsoleError('retry_original_operation','订单正在处理，请保留原操作号查询或原请求重试',409) from exc
        raise


@dispatch_endpoint(['POST'])
def renewal_quote(request, order_no):
    data = body(request)
    if set(data) != {'units'}:
        raise ConsoleError('invalid_request', '核价只接受续单份数')
    return JsonResponse(quote(find_root(order_no), data['units'], request.user))


@dispatch_endpoint(['POST'])
def renewal_confirm(request, order_no):
    data = body(request)
    if set(data) != {'operation_id','units','quote_version','received','received_amount_yuan','receipt_note'}:
        raise ConsoleError('invalid_request','请求字段不符合续单合同')
    key = strict_uuid(data['operation_id'])
    if data['received'] is not True or not isinstance(data['receipt_note'],str) or not data['receipt_note'].strip() or len(data['receipt_note'])>200:
        raise ConsoleError('invalid_receipt','请确认线下收款并填写1–200字收款说明')
    with renewal_transaction():
        operation, replayed = execute_operation(actor=request.user, operation_id=key, action='dispatch.renew_order',
            target_type='order', target_id=order_no, payload=data, reason=data['receipt_note'], order_no=order_no,
            callback=lambda op:confirm(find_root(order_no,lock=True), data, op.actor, op))
    return JsonResponse(operation.result, status=200 if replayed else 201)


@dispatch_endpoint(['GET'])
def renewal_recover(request, order_no, key):
    from django.db import transaction
    from .models import Operation
    from .audit import lock_operation_actor
    # A missing committed receipt is not proof of non-execution. Do not wait on
    # the in-flight UUID merely to answer 404; the client retains its intent.
    operation = Operation.objects.filter(pk=key,actor=request.user,action='dispatch.renew_order',
        target_type='order',target_id=order_no,status='succeeded').first()
    if operation is None:
        raise ConsoleError('not_found','尚未查到原续单，请保留原操作号稍后查询或原请求重试',404)
    from apps.common.gift_opening import gift_opening_write
    with renewal_transaction(), gift_opening_write():
        lock_operation_actor(request.user, 'dispatch.renew_order', 'order', order_no)
        return JsonResponse(operation.result)
