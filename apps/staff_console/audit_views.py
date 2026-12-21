from django.core.paginator import Paginator
from .audit import strict_uuid
from .http import api_endpoint, ok, ConsoleError
from .models import Operation
from .permissions import has_permission

def operation_data(operation):
    return {
        'id':str(operation.pk), 'operation_id':str(operation.pk),
        'actor_id':operation.actor_id, 'actor_name':operation.actor_name,
        'action':operation.action,'target_type':operation.target_type,'target_id':operation.target_id,
        'payload':operation.payload,'reason':operation.reason,'before':operation.before,
        'after':operation.after,'result':operation.result,'status':operation.status,
        'evidence_ids':operation.evidence_ids,'external_receipt_no':operation.external_receipt_no,
        'order_no':operation.order_no,'created_at':operation.created_at,'completed_at':operation.completed_at,
    }

def visible_operations(user):
    qs=Operation.objects.filter(status='succeeded')
    return qs if has_permission(user,'staff_console.view_audit') else qs.filter(actor_id=user.pk)

@api_endpoint(None,['GET'])
def operation_detail(request, operation_id):
    operation=visible_operations(request.user).filter(pk=strict_uuid(operation_id)).first()
    if operation is None:
        raise ConsoleError('operation_not_found','未找到可读取的成功操作',404)
    if operation.action in ('players.remove', 'players.restore') and not has_permission(request.user, 'staff_console.remove_players'):
        raise ConsoleError('permission_denied', '陪玩移除/恢复权限已撤销', 403)
    if operation.action == 'dispatch.create_custom':
        raise ConsoleError('dedicated_recovery_required','自定义派单请按原提交号使用 custom/submissions/ 接口恢复',403)
    if operation.action in ('dispatch.adjust_renewal','dispatch.adjust_renewal_total'):
        raise ConsoleError('dedicated_recovery_required','续单时长调整请使用专用 duration-adjustments/<原操作号>/ 接口恢复',403)
    return ok(operation_data(operation))

@api_endpoint(None,['GET'])
def audit_list(request):
    page=Paginator(visible_operations(request.user).order_by('-created_at','-id'),25).get_page(request.GET.get('page','1'))
    return ok({'results':[operation_data(o) for o in page],'page':page.number,'pages':page.paginator.num_pages,'count':page.paginator.count})
