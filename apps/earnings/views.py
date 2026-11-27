from decimal import Decimal
from django.db.models import Sum
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied

from apps.players.models import Player

from .models import PlayerEarning, Withdrawal
from .serializers import PlayerEarningSerializer, WithdrawalCreateSerializer, WithdrawalSerializer
from .services import create_withdrawal, ensure_wallet, get_earnings_config, release_due_earnings
from .withdrawals import CASH_WITHDRAWAL_COOLDOWN_HOURS, cash_withdrawal_next_at


def get_request_player(request):
    player = getattr(request.user, 'legacy_player', None)
    if player is None:
        try:
            player = request.user.player_profile
        except (AttributeError, Player.DoesNotExist):
            player = None
    from apps.accounts.models import ClientProfile
    has_removal_history = bool(player and player.user_id and ClientProfile.objects.filter(user_id=player.user_id, player_removal_review_after__isnull=False).exists())
    if not player or (player.status != Player.STATUS_APPROVED and not has_removal_history):
        raise PermissionDenied('当前账号不是已通过审核的陪玩师')
    return player


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def overview(request):
    player = get_request_player(request)
    release_due_earnings(player=player)
    wallet = ensure_wallet(player)
    config = get_earnings_config()
    earnings = PlayerEarning.objects.filter(player=player)
    totals = earnings.aggregate(
        gross_total=Sum('gross_amount'),
        commission_total=Sum('commission_amount'),
        net_total=Sum('net_amount'),
        reversed_total=Sum('reversed_amount'),
        debt_offset_total=Sum('debt_offset_amount'),
    )
    can_withdraw = bool(player.can_withdraw and wallet.debt_balance <= 0)
    if not player.can_withdraw:
        block_reason = '管理员已暂停您的提现权限，请联系客服处理'
    elif wallet.debt_balance > 0:
        block_reason = f'当前有 {wallet.debt_balance} 鱼干待抵扣，暂不能提现'
    else:
        block_reason = ''
    return Response({
        'player_id': player.id,
        'player_name': player.name,
        'completed_orders': earnings.count(),
        'accepted_orders': player.total_orders or 0,
        'default_commission_rate': Decimal('25.00'),
        'commission_policy': 'product-spec-v1',
        'commission_rate_source': 'purchased_spec',
        'supported_commission_policies': ['product-spec-v1', 'standard25-mini16-v1'],
        'mini_ordinary_commission_rate': None,
        'review_days': config.review_days,
        'min_withdrawal_amount': config.min_withdrawal_amount,
        'pending_balance': wallet.pending_balance,
        'available_balance': wallet.available_balance,
        'withdrawing_balance': wallet.withdrawing_balance,
        'withdrawn_total': wallet.withdrawn_total,
        'debt_balance': wallet.debt_balance,
        'gross_total': totals['gross_total'] or 0,
        'commission_total': totals['commission_total'] or 0,
        'net_total': totals['net_total'] or 0,
        'reversed_total': totals['reversed_total'] or 0,
        'debt_offset_total': totals['debt_offset_total'] or 0,
        'cash_withdrawal_cooldown_hours': CASH_WITHDRAWAL_COOLDOWN_HOURS,
        'cash_withdrawal_next_at': cash_withdrawal_next_at(player),
        'can_withdraw': can_withdraw,
        'withdrawal_block_reason': block_reason,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def settlements(request):
    player = get_request_player(request)
    release_due_earnings(player=player)
    queryset = (
        PlayerEarning.objects
        .filter(player=player)
        .select_related('order__package', 'order__boss_user__client_profile', 'order__commission_override')
        .prefetch_related('order__items')
        .order_by('-created_at')[:100]
    )
    return Response({
        'count': PlayerEarning.objects.filter(player=player).count(),
        'results': PlayerEarningSerializer(queryset, many=True).data,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def diamond_withdrawal_receipt(request, request_id):
    """Recovery is owner-filtered and SELECT-only, including unknown keys."""
    from rest_framework.exceptions import NotFound
    from .diamond_withdrawals import validate_request_id
    from .models import DiamondWithdrawalReceipt
    request_id = validate_request_id(request_id)
    receipt = DiamondWithdrawalReceipt.objects.select_related('withdrawal').filter(
        request_id=request_id, actor_id=request.user.pk).first()
    if not receipt:
        raise NotFound('兑换收据不存在')
    return Response(WithdrawalSerializer(receipt.withdrawal).data)


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def withdrawals(request):
    player = get_request_player(request)
    if request.method == 'GET':
        queryset = Withdrawal.objects.filter(player=player).order_by('-created_at')[:100]
        return Response({
            'count': Withdrawal.objects.filter(player=player).count(),
            'results': WithdrawalSerializer(queryset, many=True).data,
        })

    if not player.can_withdraw:
        return Response(
            {'detail': '管理员已暂停您的提现权限，请联系客服处理'},
            status=status.HTTP_403_FORBIDDEN,
        )
    serializer = WithdrawalCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = dict(serializer.validated_data)
    created = True
    if data['payment_method'] == Withdrawal.METHOD_DIAMONDS:
        from .diamond_withdrawals import exchange_fish_for_diamonds
        data.pop('payment_method')
        data.pop('account_name', None)
        data.pop('account_no', None)
        withdrawal, created = exchange_fish_for_diamonds(actor=request.user, player=player, **data)
    else:
        withdrawal = create_withdrawal(player=player, **data)
    return Response(
        WithdrawalSerializer(withdrawal).data,
        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
    )


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def withdrawal_account(request, withdrawal_no):
    from .serializers import WithdrawalAccountSerializer
    from .withdrawals import edit_withdrawal_account, get_cash_withdrawal_account
    get_request_player(request)
    if request.method == 'GET':
        withdrawal = get_cash_withdrawal_account(request.user, withdrawal_no)
        return Response({
            'withdrawal_no': withdrawal.withdrawal_no,
            'payment_method': withdrawal.payment_method,
            'account_name': withdrawal.account_name,
            'account_no': withdrawal.account_no,
        })
    serializer = WithdrawalAccountSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    withdrawal = edit_withdrawal_account(request.user, withdrawal_no, serializer.validated_data)
    return Response(WithdrawalSerializer(withdrawal).data)
