"""Opt-in roster accounting: original slot amounts, segment snapshots, fish.

Money conversion and slot tails use the existing settlement helpers. A segment
uses integer service seconds; no wall clock, client ratio or float money here.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from django.conf import settings
from rest_framework.exceptions import ValidationError
from apps.orders.staff_roster_models import StaffServiceSegment
from .models import PlayerEarning, WalletLedger
from .wallet import ZERO, get_earnings_config, get_or_lock_wallet, qmoney, write_ledger


def allocate_seconds(total, durations):
    count = sum(durations)
    if count <= 0:
        raise ValidationError({'detail': '缺少非零可信服务时间，不能分配原名额收入'})
    cents = int(qmoney(total) * 100)
    quotients = [divmod(cents * duration, count) for duration in durations]
    amounts = [q for q, r in quotients]
    # Largest remainder, then chronological segment order; exact cent conservation.
    tail = cents - sum(amounts)
    for index in sorted(range(len(amounts)), key=lambda i: (-quotients[i][1], i))[:tail]:
        amounts[index] += 1
    return [Decimal(amount) / 100 for amount in amounts]


def create_staff_order_earnings(order, completed_at=None):
    from .settlements import get_order_paid_revenue, split_money
    from django.db.models import Q
    from apps.payments.models import Refund
    if (not PlayerEarning.objects.filter(order=order, source=PlayerEarning.SOURCE_ORDER).exists()
            and Refund.objects.filter(Q(order=order) | Q(order__parent_order=order)).exclude(status=Refund.STATUS_FAILED).exists()):
        raise ValidationError({'detail': '计提前存在退款，须人工核对后处理，不能漏冲销服务工资'})
    segments = list(StaffServiceSegment.objects.filter(order=order).select_related('member__player').order_by('slot_index', 'id'))
    if any(s.end_seconds is None for s in segments):
        raise ValidationError({'detail': '服务段尚未闭合，不能生成工资'})
    total = get_order_paid_revenue(order)
    if total <= ZERO:
        raise ValidationError({'detail': '订单实付金额不正确，不能生成工资'})
    slots = sorted({s.slot_index for s in segments})
    if slots != list(range(order.required_players)):
        raise ValidationError({'detail': '原名额证据不完整，不能生成工资'})
    gross_slots = split_money(qmoney(total * Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE))), len(slots))
    by_player = defaultdict(lambda: [ZERO, ZERO, ZERO])
    for slot in slots:
        subset = [s for s in segments if s.slot_index == slot]
        amounts = allocate_seconds(gross_slots[slot], [s.end_seconds - s.start_seconds for s in subset])
        for segment, gross in zip(subset, amounts):
            if segment.commission_sources_snapshot:
                from .commission_policy import commission_for_sources
                commission, _ = commission_for_sources(gross, segment.commission_sources_snapshot)
            else:
                commission = qmoney(gross * segment.commission_rate / 100)
            net = qmoney(gross - commission)
            segment.gross_amount, segment.commission_amount, segment.net_amount = gross, commission, net
            bucket = by_player[segment.member.player_id]
            bucket[0] += gross
            bucket[1] += commission
            bucket[2] += net
    existing = list(PlayerEarning.objects.filter(order=order, source=PlayerEarning.SOURCE_ORDER).order_by('player_id'))
    expected = {pk: values for pk, values in by_player.items() if values[0] > ZERO}
    if existing:
        if {e.player_id: [e.gross_amount, e.commission_amount, e.net_amount] for e in existing} != expected:
            raise ValidationError({'detail': '已有工资与服务段不一致，停止重复计提'})
        return existing
    config = get_earnings_config()
    completed_at = completed_at or order.end_time
    earnings = {}
    for pk, (gross, commission, net) in sorted(expected.items()):
        rates = {s.commission_rate for s in segments if s.member.player_id == pk and s.gross_amount > ZERO}
        rate = next(iter(rates)) if len(rates) == 1 and None not in rates else qmoney(commission * 100 / gross)
        earning = PlayerEarning.objects.create(order=order, player_id=pk, gross_amount=gross,
            commission_rate=rate, commission_amount=commission, net_amount=net,
            status=PlayerEarning.STATUS_PENDING, review_until=completed_at + timedelta(days=config.review_days))
        wallet = get_or_lock_wallet(earning.player)
        wallet.pending_balance = qmoney(wallet.pending_balance + net)
        wallet.save(update_fields=['pending_balance', 'updated_at'])
        write_ledger(wallet, WalletLedger.TYPE_EARNING_CREATED, WalletLedger.BUCKET_PENDING, net,
            reference_type='earning', reference_id=earning.pk,
            note=f'订单 {order.order_no} 分段服务工资进入{config.review_days}天审核期')
        earnings[pk] = earning
    for segment in segments:
        segment.earning = earnings.get(segment.member.player_id)
        segment.save(update_fields=['gross_amount', 'commission_amount', 'net_amount', 'earning'])
    return list(earnings.values())
