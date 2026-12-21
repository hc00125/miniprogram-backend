from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from apps.accounts.models import ClientProfile
from apps.orders.models import Order, OrderPlayer
from apps.staff_console.audit import execute_operation, strict_uuid
from apps.staff_console.evidence import validate_evidence
from apps.staff_console.http import ConsoleError, api_endpoint, body, ok
from apps.staff_console.models import StaffAccount
from apps.staff_console.permissions import has_permission
from apps.wallet.diamonds import diamonds_to_yuan, format_diamonds
from apps.wallet.services import create_manual_wallet_adjustment, get_or_lock_wallet

from .models import ReceiptClaim
from .validation import (
    MAX_MONEY, evidence_list, identifier, positive_decimal, reference, text,
)


def authorize_locked(actor, permission, evidence_ids):
    # Same lock order as the v1.1 core: User, then StaffAccount.
    get_user_model().objects.select_for_update().get(pk=actor.pk)
    list(StaffAccount.objects.select_for_update().filter(user_id=actor.pk))
    if not has_permission(actor, permission):
        raise ConsoleError('permission_denied', '此操作权限已撤销', 403)
    validate_evidence(actor, evidence_ids, permission)


@api_endpoint(None, ['POST'])
def boss_adjustment(request):
    payload = body(request)
    strict_uuid(payload.get('operation_id'))
    direction = payload.get('direction')
    if direction not in ('credit', 'debit'):
        raise ConsoleError('invalid_direction', '调整方向不正确')
    permission = 'staff_console.' + ('credit_boss' if direction == 'credit' else 'debit_boss')
    if not has_permission(request.user, permission):
        raise ConsoleError('permission_denied', '没有此操作权限', 403)
    identifier(payload.get('boss_profile_id'))
    text(payload.get('reason'), 500)
    vouchers_required = direction == 'credit'
    external_receipt_no = reference(payload.get('external_receipt_no', ''), 128, required=vouchers_required)
    order_no = reference(payload.get('order_no', ''), 20, required=vouchers_required)
    evidence_ids = evidence_list(payload.get('evidence_ids', []), required=vouchers_required)
    profile_id = payload['boss_profile_id']
    positive_decimal(payload.get('diamonds'), 1, MAX_MONEY * 10)
    amount = diamonds_to_yuan(payload['diamonds']) * (1 if direction == 'credit' else -1)


    def callback(operation):
        authorize_locked(request.user, permission, evidence_ids)
        profile = ClientProfile.objects.select_for_update().filter(pk=profile_id).first()
        if profile is None:
            raise ConsoleError('target_not_found', '老板不存在', 404)
        if order_no:
            order = Order.objects.select_for_update().filter(order_no=order_no).first()
            if order is None or order.boss_user_id != profile.user_id or order.source != Order.SOURCE_SELF:
                raise ConsoleError('invalid_order', '小程序订单不存在或与老板不匹配')
        wallet = get_or_lock_wallet(profile)
        before = wallet.balance
        if before + amount > MAX_MONEY:
            raise ConsoleError('amount_out_of_range', '调整后余额超出允许范围')
        entry = create_manual_wallet_adjustment(profile=profile, amount=amount, reason=payload['reason'], operator=request.user)
        if external_receipt_no:
            try:
                with transaction.atomic():
                    ReceiptClaim.objects.create(external_receipt_no=external_receipt_no, direction=direction, operation=operation, ledger=entry)
            except IntegrityError:
                if ReceiptClaim.objects.filter(external_receipt_no=external_receipt_no, direction=direction).exists():
                    raise ConsoleError('receipt_conflict', '此外部交易号已用于同方向调整', 409)
                raise
        result = {'ledger_id': entry.pk, 'balance_before_diamonds': format_diamonds(before), 'balance_after_diamonds': format_diamonds(entry.balance_after), 'delta_diamonds': format_diamonds(amount)}
        return {'before': {'balance_yuan': str(before)}, 'after': {'balance_yuan': str(entry.balance_after)}, 'result': result}

    operation, replayed = execute_operation(actor=request.user, operation_id=payload['operation_id'], action='finance.' + permission.split('.')[-1], target_type='ClientProfile', target_id=profile_id, payload=payload, reason=payload['reason'], callback=callback, evidence_ids=evidence_ids, external_receipt_no=external_receipt_no, order_no=order_no)
    return ok({'operation_id': str(operation.pk), 'replayed': replayed, **operation.result})


BUCKETS = ('pending_balance', 'available_balance', 'debt_balance', 'withdrawing_balance', 'withdrawn_total')


def wallet_snapshot(wallet):
    return {field: format(getattr(wallet, field), '.2f') for field in BUCKETS}


@api_endpoint('staff_console.fine_player', ['POST'])
def player_fine(request):
    from apps.players.models import Player
    from apps.earnings.adjustments import create_and_apply_adjustment
    from apps.earnings.models import WalletAdjustment, WalletLedger
    from apps.earnings.wallet import get_or_lock_wallet as lock_player_wallet
    payload = body(request)
    strict_uuid(payload.get('operation_id'))
    player_id = identifier(payload.get('player_id'))
    amount = positive_decimal(payload.get('fish_amount'), 2, MAX_MONEY)
    text(payload.get('reason'), 500)
    reference(payload.get('order_no', ''), 20, required=False)
    evidence_ids = evidence_list(payload.get('evidence_ids', []))

    def callback(operation):
        authorize_locked(request.user, 'staff_console.fine_player', evidence_ids)
        order = None
        if payload.get('order_no'):
            order = Order.objects.select_for_update().filter(order_no=payload['order_no']).first()
            if order is None or not OrderPlayer.all_objects.filter(order=order, player_id=player_id).exists():
                raise ConsoleError('invalid_order', '订单不存在或与陪玩无合规关联')
        player = Player.objects.select_for_update().filter(pk=player_id).first()
        if player is None:
            raise ConsoleError('target_not_found', '陪玩不存在', 404)
        wallet = lock_player_wallet(player)
        before = wallet_snapshot(wallet)
        if wallet.debt_balance + max(Decimal('0.00'), amount - wallet.available_balance) > MAX_MONEY:
            raise ConsoleError('amount_out_of_range', '处罚后欠款超出允许范围')
        adjustment = create_and_apply_adjustment(player=player, adjustment_type=WalletAdjustment.TYPE_PENALTY, amount=amount, reason=payload['reason'], order=order, operator=request.user)
        wallet.refresh_from_db()
        after = wallet_snapshot(wallet)
        ledger_ids = list(WalletLedger.objects.filter(wallet=wallet, reference_type='wallet_adjustment', reference_id=str(adjustment.pk)).order_by('pk').values_list('pk', flat=True))
        result = {'adjustment_id': adjustment.pk, 'ledger_ids': ledger_ids, 'before': before, 'after': after}
        return {'before': before, 'after': after, 'result': result}

    operation, replayed = execute_operation(actor=request.user, operation_id=payload['operation_id'], action='finance.fine_player', target_type='Player', target_id=player_id, payload=payload, reason=payload['reason'], callback=callback, evidence_ids=evidence_ids, order_no=payload.get('order_no', ''))
    return ok({'operation_id': str(operation.pk), 'replayed': replayed, **operation.result})


def query_page(request, queryset):
    from django.core.paginator import Paginator, EmptyPage
    raw_page = request.GET.get('page', '1')
    if not raw_page.isascii() or not raw_page.isdecimal() or len(raw_page) > 9 or int(raw_page) < 1:
        raise ConsoleError('invalid_page', '页码必须为正整数')
    paginator = Paginator(queryset, 25)
    try:
        page = paginator.page(int(raw_page))
    except EmptyPage:
        raise ConsoleError('invalid_page', '页码超出范围')
    return page, {'page': page.number, 'pages': paginator.num_pages, 'count': paginator.count}


@api_endpoint(None, ['GET'])
def bosses(request):
    if not (has_permission(request.user, 'staff_console.credit_boss') or has_permission(request.user, 'staff_console.debit_boss')):
        raise ConsoleError('permission_denied', '没有老板资金查询权限', 403)
    query = text(request.GET.get('q', ''), 100, required=False)
    page, data = query_page(request, ClientProfile.objects.filter(nickname__icontains=query).select_related('wallet').order_by('pk'))
    data['results'] = [{'id': profile.pk, 'nickname': profile.nickname, 'diamonds': format_diamonds(profile.wallet.balance if hasattr(profile, 'wallet') else 0)} for profile in page]
    return ok(data)


@api_endpoint('staff_console.fine_player', ['GET'])
def players(request):
    from apps.players.models import Player
    query = text(request.GET.get('q', ''), 100, required=False)
    page, data = query_page(request, Player.objects.filter(name__icontains=query).select_related('wallet').order_by('pk'))
    data['results'] = [{'id': player.pk, 'name': player.name, 'available_fish': format(player.wallet.available_balance if hasattr(player, 'wallet') else Decimal(0), '.2f'), 'debt_fish': format(player.wallet.debt_balance if hasattr(player, 'wallet') else Decimal(0), '.2f')} for player in page]
    return ok(data)
