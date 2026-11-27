"""Audit-only settlement or staff handoff of legacy coin refunds.

No balance, ledger, Payment status or remote currency API is changed here.
The caller runs outside an atomic block so the payment-level coordination lock
covers the complete local commit, not just an inner savepoint.
"""
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
import hashlib
import json

from django.db import connection, transaction, OperationalError
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

MANUAL_RESOLUTION_KEY = 'wechat_coin_refund_manual_resolution'
STAFF_HANDOFF_KEY = 'wechat_coin_refund_staff_handoff'


class CoinRefundReviewRequired(Exception):
    """A local manual-takeover condition, not a fabricated WeChat error."""
    code = None


def is_manually_resolved(payload):
    return (payload or {}).get(MANUAL_RESOLUTION_KEY, {}).get('status') == 'resolved'


def is_manually_managed(payload):
    """Staff may own an unresolved balance without asserting settlement."""
    return is_manually_resolved(payload) or (payload or {}).get(
        STAFF_HANDOFF_KEY, {}).get('status') in ('pending', 'completed')


@contextmanager
def coin_refund_payment_lock(payment_id):
    key = int.from_bytes(hashlib.sha256(
        ('coin-refund-payment:' + str(payment_id)).encode()).digest()[:8], 'big', signed=True)
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_try_advisory_lock(%s)', [key])
        acquired = cursor.fetchone()[0]
    if not acquired:
        raise ValidationError({'code': 'COIN_REFUND_BUSY', 'detail': '该笔旧退钻正在处理，请稍后重试'})
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_unlock(%s)', [key])


def _allocation_rows(allocations):
    grouped = {}
    for item in allocations:
        try:
            ledger_id = int(item['ledger_id'])
            amount = Decimal(str(item['amount_yuan']))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise ValidationError({'detail': '人工流水及其分配金额不正确'})
        if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal('.01')):
            raise ValidationError({'detail': '分配金额必须为精确到分的正数'})
        grouped[ledger_id] = grouped.get(ledger_id, Decimal('0')) + amount
    if not grouped:
        raise ValidationError({'detail': '请关联已发生的人工扣款流水'})
    return [{'ledger_id': pk, 'amount_yuan': format(amount, '.2f')}
            for pk, amount in sorted(grouped.items())]


def resolve_coin_refund_manually(*, refund_no, actor, allocations, reason, apply=False):
    from django.contrib.admin.models import LogEntry, CHANGE
    from django.contrib.auth import get_user_model
    from django.contrib.contenttypes.models import ContentType
    from apps.payments.models import Refund, Payment
    from apps.orders.models import Order
    from .models import ClientWallet, ClientWalletLedger
    from .coin_sync import _refund_coin_units, _payload_coin_scale
    from .diamonds import coin_units_to_yuan

    if connection.in_atomic_block:
        raise RuntimeError('Manual coin refund resolution requires an outermost transaction')
    reason = str(reason or '').strip()
    if not reason:
        raise ValidationError({'detail': '人工结清必须填写已核实的处理原因'})
    normalized = _allocation_rows(allocations)
    source = Refund.objects.filter(refund_no=refund_no).select_related('order').first()
    if source is None:
        raise ValidationError({'detail': '旧退款不存在'})
    with coin_refund_payment_lock(source.payment_id):
        try:
            with transaction.atomic():
                # Legacy Refund.save can own the refund before it asks for the
                # wallet. NOWAIT avoids a wallet->refund / refund->wallet cycle.
                order = Order.objects.select_for_update(nowait=True, no_key=True).get(pk=source.order.pk)
                wallet = ClientWallet.objects.select_for_update(nowait=True, of=('self',)).get(
                    profile__user_id=order.boss_user_id)
                refund = Refund.objects.select_for_update(nowait=True).get(pk=source.pk)
                current_actor = get_user_model().objects.get(pk=actor.pk)
                if not current_actor.is_staff or not current_actor.has_perm('wallet.change_clientwallet'):
                    raise PermissionDenied('需要已有的钱包调整权限才能确认历史退钻结清')
                payment = Payment.objects.get(pk=refund.payment_id)
                payload = dict(refund.notify_payload or {})
                if (refund.status != Refund.STATUS_SUCCEEDED or payment.channel != 'balance'
                        or refund.order_id != payment.order_id or refund.order_id != source.order_id
                        or refund.payment_id != source.payment_id or payload.get('checkout_refund_id')):
                    raise ValidationError({'detail': '该记录不属于原订单的已入账coin退款'})
                units = _refund_coin_units(payload)
                if units <= 0 or payload.get('wechat_coin_refund_status') == 'succeeded':
                    raise ValidationError({'detail': '该退款没有需要人工结清的coin份额'})
                amount = coin_units_to_yuan(units, units_per_yuan=_payload_coin_scale(payload))
                if sum(Decimal(a['amount_yuan']) for a in normalized) != amount:
                    raise ValidationError({'detail': '关联人工扣款份额必须与待结清coin份额一致'})
                existing = payload.get(MANUAL_RESOLUTION_KEY)
                if existing:
                    if (existing.get('status') != 'resolved' or existing['allocations'] != normalized
                            or existing['reason'] != reason):
                        raise ValidationError({'detail': '旧退款已有不同的人工结清记录，不能覆盖'})
                    return {'refund_no': refund.refund_no, 'status': 'resolved_manually',
                            'replayed': True, 'resolution': existing, 'wallet_balance_changed': False}
                entries = {e.pk: e for e in ClientWalletLedger.objects.filter(
                    wallet=wallet, pk__in=[a['ledger_id'] for a in normalized])}
                used = {}
                # Claims belong to immutable ledger IDs, not today's mutable
                # Order owner. Editing an old order cannot free its claims.
                for previous in Refund.objects.filter(**{
                        'notify_payload__' + MANUAL_RESOLUTION_KEY + '__status': 'resolved'}).exclude(
                        pk=refund.pk).values_list('notify_payload', flat=True):
                    if is_manually_resolved(previous):
                        for allocation in previous[MANUAL_RESOLUTION_KEY]['allocations']:
                            pk = allocation['ledger_id']
                            used[pk] = used.get(pk, Decimal('0')) + Decimal(allocation['amount_yuan'])
                for allocation in normalized:
                    pk = allocation['ledger_id']; entry = entries.get(pk)
                    if (entry is None or entry.entry_type != ClientWalletLedger.TYPE_ADMIN_ADJUST
                            or entry.amount >= 0 or entry.created_at < refund.created_at):
                        raise ValidationError({'detail': '请关联同一老板在退款后发生的人工扣款流水'})
                    if used.get(pk, Decimal('0')) + Decimal(allocation['amount_yuan']) > -entry.amount:
                        raise ValidationError({'detail': '人工扣款流水可关联金额不足，不能重复占用'})
                resolution = {'status': 'resolved', 'kind': 'existing_manual_debit',
                              'refund_id': refund.pk, 'payment_id': payment.pk,
                              'wallet_id': wallet.pk, 'user_id': order.boss_user_id,
                              'amount_yuan': format(amount, '.2f'), 'allocations': normalized,
                              'actor_id': current_actor.pk, 'reason': reason,
                              'resolved_at': timezone.now().isoformat()}
                result = {'refund_no': refund.refund_no, 'status': 'resolved_manually' if apply else 'preview',
                          'replayed': False, 'resolution': resolution, 'wallet_balance_changed': False}
                if not apply:
                    return result
                payload[MANUAL_RESOLUTION_KEY] = resolution
                if STAFF_HANDOFF_KEY in payload:
                    payload[STAFF_HANDOFF_KEY] = {
                        **payload[STAFF_HANDOFF_KEY], 'status': 'completed',
                        'completed_at': resolution['resolved_at']}
                if 'wechat_coin_refund_review' in payload:
                    payload['wechat_coin_refund_review'] = {
                        **payload['wechat_coin_refund_review'], 'status': 'resolved_manually'}
                # update, not save: do not retrigger the refund-credit signal.
                Refund.objects.filter(pk=refund.pk).update(notify_payload=payload)
                LogEntry.objects.log_action(
                    user_id=current_actor.pk, content_type_id=ContentType.objects.get_for_model(Refund).pk,
                    object_id=str(refund.pk), object_repr=refund.refund_no, action_flag=CHANGE,
                    change_message=json.dumps([{'changed': {'fields': ['coin退款人工结清关联']},
                                                'coin_refund_manual_resolution': resolution}], ensure_ascii=False))
                return result
        except OperationalError as exc:
            cause = exc.__cause__ or exc
            code = getattr(cause, 'sqlstate', None) or getattr(cause, 'pgcode', None)
            if code in ('55P03', '40P01', '40001'):
                raise ValidationError({'code': 'COIN_REFUND_BUSY', 'detail': '退款或钱包正在处理，请稍后重试'}) from exc
            raise


def handoff_coin_refund_to_staff(*, refund_no, actor, reason, apply=False):
    """Transfer auto-sync responsibility only; customer support handles money."""
    from django.contrib.admin.models import LogEntry, CHANGE
    from django.contrib.auth import get_user_model
    from django.contrib.contenttypes.models import ContentType
    from apps.payments.models import Refund, Payment
    from apps.orders.models import Order
    from .models import ClientWallet
    from .coin_sync import _refund_coin_units, _payload_coin_scale
    from .diamonds import coin_units_to_yuan

    if connection.in_atomic_block:
        raise RuntimeError('Staff coin refund handoff requires an outermost transaction')
    reason = str(reason or '').strip()
    if not reason:
        raise ValidationError({'detail': '请填写转交客服处理的原因'})
    source = Refund.objects.filter(refund_no=refund_no).select_related('order').first()
    if source is None:
        raise ValidationError({'detail': '旧退款不存在'})
    with coin_refund_payment_lock(source.payment_id):
        try:
            with transaction.atomic():
                order = Order.objects.select_for_update(nowait=True, no_key=True).get(pk=source.order.pk)
                wallet = ClientWallet.objects.select_for_update(nowait=True, of=('self',)).get(
                    profile__user_id=order.boss_user_id)
                refund = Refund.objects.select_for_update(nowait=True).get(pk=source.pk)
                current_actor = get_user_model().objects.get(pk=actor.pk)
                if not current_actor.is_staff or not current_actor.has_perm('wallet.change_clientwallet'):
                    raise PermissionDenied('需要已有的钱包调整权限才能转交历史退钻')
                payment = Payment.objects.get(pk=refund.payment_id)
                payload = dict(refund.notify_payload or {})
                if (refund.status != Refund.STATUS_SUCCEEDED or payment.channel != 'balance'
                        or refund.order_id != payment.order_id or refund.order_id != source.order_id
                        or refund.payment_id != source.payment_id or payload.get('checkout_refund_id')):
                    raise ValidationError({'detail': '该记录不属于原订单的已入账coin退款'})
                units = _refund_coin_units(payload)
                if units <= 0 or payload.get('wechat_coin_refund_status') == 'succeeded':
                    raise ValidationError({'detail': '该退款没有需要转交客服的coin份额'})
                if is_manually_resolved(payload):
                    return {'refund_no': refund.refund_no, 'status': 'resolved_manually',
                            'replayed': True, 'resolution': payload[MANUAL_RESOLUTION_KEY],
                            'wallet_balance_changed': False}
                existing = payload.get(STAFF_HANDOFF_KEY)
                if existing:
                    return {'refund_no': refund.refund_no, 'status': 'staff_' + existing['status'],
                            'replayed': True, 'handoff': existing, 'wallet_balance_changed': False}
                amount = coin_units_to_yuan(units, units_per_yuan=_payload_coin_scale(payload))
                handoff = {'status': 'pending', 'refund_id': refund.pk, 'payment_id': payment.pk,
                           'wallet_id': wallet.pk, 'user_id': order.boss_user_id,
                           'amount_yuan': format(amount, '.2f'),
                           'balance_yuan_at_handoff': format(wallet.balance, '.2f'),
                           'actor_id': current_actor.pk, 'reason': reason,
                           'handed_off_at': timezone.now().isoformat()}
                result = {'refund_no': refund.refund_no, 'status': 'staff_pending' if apply else 'preview',
                          'replayed': False, 'handoff': handoff, 'wallet_balance_changed': False}
                if not apply:
                    return result
                payload[STAFF_HANDOFF_KEY] = handoff
                if 'wechat_coin_refund_review' in payload:
                    payload['wechat_coin_refund_review'] = {
                        **payload['wechat_coin_refund_review'], 'status': 'staff_pending'}
                Refund.objects.filter(pk=refund.pk).update(notify_payload=payload)
                LogEntry.objects.log_action(
                    user_id=current_actor.pk, content_type_id=ContentType.objects.get_for_model(Refund).pk,
                    object_id=str(refund.pk), object_repr=refund.refund_no, action_flag=CHANGE,
                    change_message=json.dumps([{'changed': {'fields': ['coin退款转客服待处理（余额不变）']},
                                                'coin_refund_staff_handoff': handoff}], ensure_ascii=False))
                return result
        except OperationalError as exc:
            cause = exc.__cause__ or exc
            code = getattr(cause, 'sqlstate', None) or getattr(cause, 'pgcode', None)
            if code in ('55P03', '40P01', '40001'):
                raise ValidationError({'code': 'COIN_REFUND_BUSY', 'detail': '退款或钱包正在处理，请稍后重试'}) from exc
            raise
