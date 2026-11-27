"""Session/CSRF cumulative renewal adapter; no client-supplied price or units."""
import re
from django.http import JsonResponse
from .business_views import dispatch_endpoint
from .http import body, ConsoleError
from .audit import strict_uuid, execute_operation, lock_operation_actor
from .permissions import has_permission
from .renewal_views import renewal_transaction
from .models import Operation
from . import renewal_totals as service


def authorize(actor):
    if not has_permission(actor,'staff_console.adjust_renewals'):
        raise ConsoleError('permission_denied','没有调整续单时长权限',403)


@dispatch_endpoint(['POST'])
def total_preview(request,order_no):
    authorize(request.user);data=body(request)
    if set(data)!={'target_hours'}:
        raise ConsoleError('invalid_request','预览只接受累计目标时长')
    dto,_=service.build_preview(service.find_root(order_no),service.single.hours_input(data['target_hours']),request.user)
    return JsonResponse(dto)


@dispatch_endpoint(['POST'])
def total_adjustment(request,order_no):
    authorize(request.user);data=body(request)
    expected={'operation_id','target_hours','quote_version','reason','service_unperformed_confirmed','refund_unpaid_confirmed',
        'received','received_amount_yuan','receipt_note'}
    if set(data)!=expected:
        raise ConsoleError('invalid_request','请求字段不符合累计续单调整合同')
    key=strict_uuid(data['operation_id']);service.single.hours_input(data['target_hours'])
    if not isinstance(data['quote_version'],str) or not data['quote_version']:
        raise ConsoleError('invalid_quote','需要原核价版本')
    if not isinstance(data['reason'],str) or not data['reason'].strip() or len(data['reason'])>2000:
        raise ConsoleError('invalid_reason','必须填写原因，最多2000字')
    if data['service_unperformed_confirmed'] is not True:
        raise ConsoleError('service_confirmation_required','请求缺少兼容确认标记，请刷新页面')
    if data['refund_unpaid_confirmed'] is not True:
        raise ConsoleError('refund_confirmation_required','必须核实原款未实际退款；不明或已退请人工核对')
    if (type(data['received']) is not bool or not isinstance(data['received_amount_yuan'],str)
            or not re.fullmatch(r'(0|[1-9][0-9]{0,9})\.[0-9]{2}',data['received_amount_yuan'])
            or not isinstance(data['receipt_note'],str) or len(data['receipt_note'])>200
            or (data['received'] and (data['received_amount_yuan']=='0.00' or not data['receipt_note'].strip()))
            or (not data['received'] and (data['received_amount_yuan']!='0.00' or data['receipt_note']!=''))):
        raise ConsoleError('invalid_receipt','仅本次新增购买可登记实收，金额须规范到分，收款说明1–200字')
    service.find_root(order_no)
    with renewal_transaction():
        op,replay=execute_operation(actor=request.user,operation_id=key,action=service.ACTION,target_type='order',target_id=order_no,
            payload=data,reason=data['reason'],order_no=order_no,callback=lambda op:service.commit(order_no,data,op.actor,op))
    return JsonResponse(op.result,status=200 if replay or op.result['no_change'] else 201)


@dispatch_endpoint(['GET'])
def total_recover(request,order_no,key):
    authorize(request.user);root=service.find_root(order_no);service.single.check_customer_readonly(root)
    op=Operation.objects.filter(pk=key,actor=request.user,action=service.ACTION,target_type='order',target_id=order_no,status='succeeded').first()
    if op is None:
        raise ConsoleError('not_found','尚未查到原操作；404不证明未执行，请保留原操作号',404)
    from apps.common.gift_opening import gift_opening_write
    with renewal_transaction(),gift_opening_write():
        lock_operation_actor(request.user,service.ACTION,'order',order_no)
        return JsonResponse(op.result)
