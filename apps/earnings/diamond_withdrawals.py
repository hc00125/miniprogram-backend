"""Local fish -> diamonds transfer. No recharge or provider API is involved."""
from decimal import Decimal, InvalidOperation
import hashlib
import uuid

from django.contrib.auth import get_user_model
from django.db import OperationalError, transaction
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from apps.accounts.models import ClientProfile
from apps.players.models import Player
from apps.common.gift_opening import gift_opening_write
from django.utils import timezone
from apps.wallet.models import ClientWalletLedger
from apps.wallet.services import get_or_lock_wallet as lock_client_wallet, write_wallet_ledger
from apps.wallet.diamonds import yuan_to_diamonds
from .models import DiamondWithdrawalReceipt, PlayerEarning, WalletLedger, Withdrawal, WithdrawalAllocation
from .wallet import ZERO, get_or_lock_wallet, qmoney, write_ledger
from .withdrawals import generate_withdrawal_no


MAX_FISH = Decimal('9999999999')


def validate_diamond_amount(value):
    if isinstance(value, bool):
        raise ValidationError({'amount': '兑换鱼干必须为大于等于1的有限整数'})
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({'amount': '兑换鱼干必须为大于等于1的有限整数'})
    if not amount.is_finite() or amount < 1 or amount > MAX_FISH or amount != amount.to_integral_value():
        raise ValidationError({'amount': '兑换鱼干必须为大于等于1的有限整数，且不超过9999999999'})
    return amount


def validate_request_id(value):
    if type(value) is not str:
        raise ValidationError({'request_id': '请提供原始规范小写UUID字符串'})
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError):
        raise ValidationError({'request_id': '请提供原始规范小写UUID字符串'})
    if str(parsed) != value:
        raise ValidationError({'request_id': '请提供原始规范小写UUID字符串'})
    return value


def request_lock_id(request_id):
    # Hash the FULL parsed UUID, never Python hash() (process-randomized).
    parsed = uuid.UUID(validate_request_id(request_id))
    return int.from_bytes(hashlib.sha256(b'fish-diamond-v1:' + parsed.bytes).digest()[:8], 'big', signed=True)


class DiamondConflict(APIException):
    status_code = 409
    default_code = 'diamond_exchange_conflict'


def exchange_fish_for_diamonds(*, actor, player, amount, request_id=None, request_note=''):
    from django.db import connection
    request_id = validate_request_id(request_id)
    amount = validate_diamond_amount(amount)
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute('SHOW lock_timeout')
                previous_timeout = cursor.fetchone()[0]
                # Legacy cash/release/refund writers have other lock orders.
                # Never wait forever or propagate their inversion as half money.
                cursor.execute("SELECT set_config('lock_timeout', '1500ms', true)")
                cursor.execute('SELECT pg_advisory_xact_lock(%s)', [request_lock_id(request_id)])
            result = _exchange_locked(actor=actor, player=player, amount=amount,
                request_id=request_id, request_note=request_note)
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('lock_timeout', %s, true)", [previous_timeout])
            return result
    except OperationalError as exc:
        # Catch outside atomic: the whole transfer/savepoint is already rolled
        # back. Retry only with the same key (a lost response may have committed).
        if (getattr(exc.__cause__, 'pgcode', None) or getattr(exc.__cause__, 'sqlstate', None)) in {'55P03', '40P01', '40001'}:
            raise DiamondConflict('余额正在变更，请稍后使用原request_id恢复或重试；本次事务已回滚') from exc
        raise


@transaction.atomic
@gift_opening_write()
def _exchange_locked(*, actor, player, amount, request_id, request_note=''):
    profile = ClientProfile.objects.filter(user_id=actor.pk).first()
    if not profile:
        raise PermissionDenied('当前账号未绑定本人钻石钱包资料')
    # ClientWallet precedes User/Profile/Player: gift purchases already use this
    # order. G (gift_opening_write) precedes them all for real restriction-admin
    # Profile -> Player writes and automatic restriction expiry.
    client_wallet = lock_client_wallet(profile)
    current = get_user_model().objects.select_for_update(no_key=True).get(pk=actor.pk)
    profile = ClientProfile.objects.select_for_update(no_key=True).get(pk=profile.pk)
    player = Player.objects.select_for_update(no_key=True).get(pk=player.pk)
    if not current.is_active or profile.user_id != current.pk or player.user_id != current.pk:
        raise PermissionDenied('只能将本人鱼干兑换到本人钻石钱包')
    from apps.accounts.access import ensure_account_operational, refresh_expired_account_restriction
    refresh_expired_account_restriction(profile)
    current.client_profile = profile
    ensure_account_operational(current)
    # The legacy account gate exempts staff. A player converting personal funds
    # must not inherit that exemption, even when their User also has admin flags.
    if profile.account_status != ClientProfile.ACCOUNT_STATUS_ACTIVE:
        raise PermissionDenied('当前账户受限，不能兑换钻石')
    if player.status != Player.STATUS_APPROVED and not profile.player_removal_review_after:
        raise PermissionDenied('当前账号不是已通过审核的陪玩师')
    if not player.can_withdraw:
        raise PermissionDenied('管理员已暂停您的提现权限，请联系客服处理')
    wallet = get_or_lock_wallet(player)
    if wallet.debt_balance > ZERO:
        raise ValidationError({'detail': '当前有鱼干待抵扣，暂不能提现'})
    previous = DiamondWithdrawalReceipt.objects.select_related('withdrawal').filter(request_id=request_id).first()
    if previous:
        if (previous.actor_id != current.pk or previous.withdrawal.player_id != player.pk
                or previous.target_profile_id != profile.pk or previous.diamond_amount != amount):
            raise DiamondConflict('请求标识已使用或请求金额不一致，请使用原请求恢复')
        return previous.withdrawal, False
    if wallet.available_balance < amount:
        raise ValidationError({'amount': '可提现鱼干不足'})
    maximum_balance = Decimal('9999999999.99')
    if (client_wallet.balance + amount / Decimal('10') > maximum_balance
            or wallet.withdrawn_total + amount > maximum_balance):
        raise ValidationError({'amount': '本次兑换将超过钱包账务金额上限，请联系客服处理'})
    withdrawal = Withdrawal.objects.create(withdrawal_no=generate_withdrawal_no(), player=player,
        wallet=wallet, amount=amount, payment_method=Withdrawal.METHOD_DIAMONDS,
        status=Withdrawal.STATUS_PAID, paid_at=timezone.now(), account_name='', account_no='', request_note=request_note)
    remaining = amount
    earnings = PlayerEarning.objects.select_for_update().filter(player=player, status='available',
        available_amount__gt=ZERO).order_by('available_at', 'id')
    for earning in earnings:
        if remaining <= ZERO:
            break
        allocated = min(earning.available_amount, remaining)
        earning.available_amount = qmoney(earning.available_amount - allocated)
        earning.withdrawn_amount = qmoney(earning.withdrawn_amount + allocated)
        earning.save(update_fields=['available_amount', 'withdrawn_amount', 'updated_at'])
        WithdrawalAllocation.objects.create(withdrawal=withdrawal, earning=earning, amount=allocated)
        remaining -= allocated
    wallet.available_balance = qmoney(wallet.available_balance - amount)
    wallet.withdrawn_total = qmoney(wallet.withdrawn_total + amount)
    wallet.save(update_fields=['available_balance', 'withdrawn_total', 'updated_at'])
    for bucket, delta in [(WalletLedger.BUCKET_AVAILABLE, -amount), (WalletLedger.BUCKET_WITHDRAWN, amount)]:
        write_ledger(wallet, WalletLedger.TYPE_WITHDRAWAL_PAID, bucket, delta,
            reference_type='withdrawal', reference_id=withdrawal.withdrawal_no, note='本人鱼干兑换钻石，自动完成')
    credit, _ = write_wallet_ledger(client_wallet, ClientWalletLedger.TYPE_FISH_DIAMOND_EXCHANGE,
        amount / Decimal('10'), reference_type='withdrawal', reference_id=withdrawal.withdrawal_no,
        note='本人鱼干兑换钻石（非充值，不可微信原路退款）')
    DiamondWithdrawalReceipt.objects.create(request_id=request_id, withdrawal=withdrawal, actor=actor,
        target_profile=profile, client_ledger=credit, diamond_amount=int(amount),
        diamond_balance_after=yuan_to_diamonds(client_wallet.balance))
    return withdrawal, True
