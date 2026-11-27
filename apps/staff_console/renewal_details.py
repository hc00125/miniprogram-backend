"""All renewal history, distinguishing original cash from effective service."""
from decimal import Decimal
from .http import ConsoleError
from .permissions import has_permission
from .models import RenewalPurchase
from .renewal_adjustments import original_receipt, build_preview, text, decimal, money
from apps.orders.models import Order
from apps.dispatch.models import DispatchReceipt


def adjustment_detail(root,actor):
    children=list(root.renewal_orders.filter(order_type='renewal').order_by('renewal_index','id'))
    effective=money(root.total_amount)+sum((money(c.total_amount) for c in children if c.paid and c.status==Order.STATUS_COMPLETED),Decimal('0'))
    receipts=list(DispatchReceipt.objects.filter(order_id__in=[root.pk]+[c.pk for c in children]))
    received=sum((r.received_amount for r in receipts),Decimal('0'))
    records=[]
    may_adjust=has_permission(actor,'staff_console.adjust_renewals')
    # Existing dispatch readers retain history; only the new action is gated.
    for child in children:
        row=dict(order_no=child.order_no,index=child.renewal_index,original_hours=None,original_amount_yuan=None,
            original_received_amount_yuan=None,original_receipt_id=None,original_status=None,original_paid=None,
            effective_hours=format(decimal(child.booked_hours).normalize(),'f'),effective_amount_yuan=text(money(child.total_amount)),
            status=child.status,adjustment_version=0,can_adjust=False,block_reason='',pending_refund_yuan=None,adjustments=[])
        purchase=RenewalPurchase.objects.filter(order=child).first()
        if purchase:
            events=list(purchase.adjustments.select_related('operation').order_by('version'))
            row.update(original_hours=str(purchase.original_hours),original_amount_yuan=text(purchase.original_amount),
                original_received_amount_yuan=text(purchase.received_amount),original_receipt_id=purchase.receipt_id,
                original_status=purchase.snapshot['original_status'],original_paid=purchase.snapshot['original_paid'],
                adjustment_version=events[-1].version if events else 0,
                pending_refund_yuan=text(events[-1].pending_refund) if events else None,
                adjustments=[dict(operation_id=str(e.operation_id),actor_name=e.operation.actor_name,reason=e.operation.reason,
                    before_hours=str(e.before_hours),after_hours=str(e.after_hours),created_at=e.created_at.isoformat()) for e in events])
        else:
            try:
                receipt,op,hours,amount=original_receipt(child)
                row.update(original_hours=str(hours),original_amount_yuan=text(amount),original_received_amount_yuan=text(receipt.received_amount),
                    original_receipt_id=receipt.pk,original_status=Order.STATUS_COMPLETED,original_paid=True)
                if child.status==Order.STATUS_COMPLETED and decimal(child.booked_hours)==hours and money(child.total_amount)==amount:
                    row['pending_refund_yuan']='0.00'
            except ConsoleError as exc:
                row['block_reason']=exc.message
        if not may_adjust:
            row['block_reason']=row['block_reason'] or '没有调整续单时长权限'
        else:
            try:
                current=decimal(child.booked_hours)
                if current!=current.to_integral_value():
                    raise ConsoleError('unrepresentable_hours','原购买不能按整小时精确调整',409)
                dto,_=build_preview(child,int(current),actor)
                row.update(can_adjust=dto['can_submit'],block_reason=dto['block_reason'])
            except ConsoleError as exc:
                row.update(can_adjust=False,block_reason=exc.message)
        records.append(row)
    return dict(renewal_adjustment_records=records,effective_service_amount_yuan=text(effective),
        recorded_received_amount_yuan=text(received))
