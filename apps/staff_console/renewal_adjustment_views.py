"""Direct dispatch-compatible JSON; real session, actor, CSRF and audit."""
from django.http import JsonResponse
from .business_views import dispatch_endpoint
from .permissions import has_permission
from .http import body, ConsoleError
from .audit import strict_uuid, execute_operation, lock_operation_actor
from .models import Operation
from .renewal_views import renewal_transaction
from . import renewal_adjustments as service


def authorize(actor):
    if not has_permission(actor,'staff_console.adjust_renewals'):
        raise ConsoleError('permission_denied','没有调整续单时长权限',403)


@dispatch_endpoint(['POST'])
def duration_preview(request,renewal_no):
    authorize(request.user)
    data=body(request)
    if set(data) != {'target_hours'}:
        raise ConsoleError('invalid_request','预览只接受目标时长')
    target=service.hours_input(data['target_hours'])
    dto,_=service.build_preview(service.find_child(renewal_no),target,request.user)
    return JsonResponse(dto)


@dispatch_endpoint(['POST'])
def duration_adjustment(request,renewal_no):
    authorize(request.user)
    data=body(request)
    if set(data) != {'operation_id','target_hours','quote_version','reason','service_unperformed_confirmed','refund_unpaid_confirmed'}:
        raise ConsoleError('invalid_request','请求字段不符合续单调整合同')
    key=strict_uuid(data['operation_id'])
    service.hours_input(data['target_hours'])
    if not isinstance(data['quote_version'],str) or not data['quote_version']:
        raise ConsoleError('invalid_quote','需要原核价版本')
    if not isinstance(data['reason'],str) or not data['reason'].strip() or len(data['reason'])>2000:
        raise ConsoleError('invalid_reason','必须填写原因，最多2000字')
    if data['service_unperformed_confirmed'] is not True:
        raise ConsoleError('service_confirmation_required','请求缺少兼容确认标记，请刷新页面')
    if data['refund_unpaid_confirmed'] is not True:
        raise ConsoleError('refund_confirmation_required','必须核实未实际退款；不明或已退请人工对账')
    child=service.find_child(renewal_no)
    with renewal_transaction():
        op,replay=execute_operation(actor=request.user,operation_id=key,action='dispatch.adjust_renewal',
            target_type='order',target_id=renewal_no,payload=data,reason=data['reason'],order_no=child.parent_order.order_no,
            callback=lambda operation:service.commit(renewal_no,data,operation.actor,operation))
    return JsonResponse(op.result,status=200 if replay or op.result['no_change'] else 201)


@dispatch_endpoint(['GET'])
def duration_recover(request,renewal_no,key):
    authorize(request.user)
    child=service.find_child(renewal_no)
    service.check_customer_readonly(child.parent_order)
    op=Operation.objects.filter(pk=key,actor=request.user,action='dispatch.adjust_renewal',
        target_type='order',target_id=renewal_no,status='succeeded').first()
    if op is None:
        raise ConsoleError('not_found','尚未查到原操作；404不证明未执行，请保留原操作号',404)
    from apps.common.gift_opening import gift_opening_write
    with renewal_transaction(), gift_opening_write():
        lock_operation_actor(request.user,'dispatch.adjust_renewal','order',renewal_no)
        return JsonResponse(op.result)
