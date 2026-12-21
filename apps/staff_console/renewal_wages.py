"""Pure proof and exact assertions around the existing pending wage writer."""
from decimal import Decimal
from django.conf import settings
from django.db.models import Q
from apps.orders.models import Order
from apps.earnings.models import PlayerEarning, PlayerWallet, WalletLedger, WithdrawalAllocation
from apps.earnings.settlements import split_money, get_commission_rate
from apps.earnings.wallet import qmoney


def checked_wages(root, source, total, target_amount):
    from .renewal_adjustments import fail, text, fields, normalized
    members=source['members']
    earnings=list(PlayerEarning.objects.filter(Q(order=root)|Q(order__parent_order=root)).order_by('id'))
    if earnings:
        if root.status != Order.STATUS_COMPLETED or len(earnings)!=len(members) or [e.player_id for e in earnings] != [m.player_id for m in members]:
            fail('incomplete_wages','原单工资不完整或工资分尾顺序与原成员不一致')
        if any(e.order_id!=root.pk or e.source!='order' or e.surcharge_id is not None for e in earnings):
            fail('incomplete_wages','存在非原单基本工资来源，请人工核对')
        if (any(e.status!='pending' or e.available_at is not None or e.freeze_reason or any(
                getattr(e,f)!=0 for f in ('reversed_amount','debt_offset_amount','available_amount','withdrawing_amount','withdrawn_amount')) for e in earnings)
                or WithdrawalAllocation.objects.filter(earning_id__in=[e.pk for e in earnings]).exists()):
            fail('wages_not_pending','工资已冲销、冻结、审核或进入提现，不能自动调整')
    elif root.status==Order.STATUS_COMPLETED:
        fail('incomplete_wages','原单已完成但没有完整基本工资，不能推断未结算')
    multiplier=Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE))
    before=split_money(qmoney(total*multiplier),len(members))
    after=split_money(qmoney((total-source['amount']+target_amount)*multiplier),len(members))
    changes=[]; expected=[]; quote=[]
    for i,member in enumerate(members):
        rate=get_commission_rate(root,member)
        commission=qmoney(before[i]*rate/100); net=qmoney(before[i]-commission)
        new_commission=qmoney(after[i]*rate/100); new_net=qmoney(after[i]-new_commission)
        earning=earnings[i] if earnings else None
        if earning:
            if (earning.gross_amount,earning.commission_rate,earning.commission_amount,earning.net_amount,earning.source_snapshot)!=(before[i],rate,commission,net,{}):
                fail('wage_source_mismatch','现有工资与冻结购买来源计算不一致，不能覆盖手工历史')
            if not earning.review_until or earning.review_until < root.end_time:
                fail('wage_source_mismatch','工资审核期与原完成证据不一致')
            wallet=PlayerWallet.objects.filter(player_id=member.player_id).first()
            ledger=list(WalletLedger.objects.filter(reference_type='earning',reference_id=earning.pk).order_by('id'))
            if (wallet is None or wallet.pending_balance < net
                    or len([l for l in ledger if l.entry_type=='earning_created'])!=1
                    or any(l.wallet_id!=wallet.pk or l.bucket!='pending' or l.entry_type not in ('earning_created','earning_adjusted') for l in ledger)
                    or sum((l.delta for l in ledger),Decimal('0'))!=net):
                fail('wage_source_mismatch','工资流水或审核中余额不能证明完整来源')
            expected.append(dict(earning_id=earning.pk,player_id=member.player_id,gross=after[i],rate=rate,
                commission=new_commission,net=new_net,review_until=earning.review_until,
                wallet=fields(wallet,('id','pending_balance','available_balance','withdrawing_balance','withdrawn_total','debt_balance')),
                ledger_ids=[l.pk for l in ledger]))
            quote.append(dict(earning=fields(earning,('id','player_id','gross_amount','commission_rate','commission_amount',
                'net_amount','review_until','status','source_snapshot','updated_at')),wallet=expected[-1]['wallet'],ledger_ids=expected[-1]['ledger_ids']))
        changes.append(dict(player_id=member.player_id,player_name=member.player.name,earning_id=earning.pk if earning else None,
            before_net_fish=text(net),after_net_fish=text(new_net),delta_net_fish=text(new_net-net),applied_to_pending=bool(earning)))
    source['wage_expected']=expected
    source['wage_quote']=quote
    return changes


def apply_pending(root, source, changes, actor):
    if not source['wage_expected']:
        return
    from apps.earnings.settlements import recalculate_pending_order_earnings
    recalculated=recalculate_pending_order_earnings(root,operator=actor)
    if [e.pk for e in recalculated]!=[r['earning_id'] for r in source['wage_expected']]:
        raise RuntimeError('pending recalculation identity differs from preview')
    for expected,change in zip(source['wage_expected'],changes):
        e=PlayerEarning.objects.get(pk=expected['earning_id'])
        if (e.gross_amount,e.commission_rate,e.commission_amount,e.net_amount,e.review_until,e.status)!=(
                expected['gross'],expected['rate'],expected['commission'],expected['net'],expected['review_until'],'pending'):
            raise RuntimeError('pending recalculation differs from preview')
        wallet=PlayerWallet.objects.get(pk=expected['wallet']['id'])
        delta=Decimal(change['delta_net_fish'])
        if wallet.pending_balance != Decimal(expected['wallet']['pending_balance'])+delta or any(
                getattr(wallet,f)!=Decimal(expected['wallet'][f]) for f in ('available_balance','withdrawing_balance','withdrawn_total','debt_balance')):
            raise RuntimeError('pending recalculation changed unrelated buckets')
        ledgers=list(WalletLedger.objects.filter(reference_type='earning',reference_id=e.pk).exclude(pk__in=expected['ledger_ids']))
        if len(ledgers)!=(1 if delta else 0):
            raise RuntimeError('pending recalculation must write exactly one delta ledger')
        if ledgers and (ledgers[0].entry_type,ledgers[0].bucket,ledgers[0].delta,ledgers[0].balance_after,ledgers[0].operator_id)!=(
                'earning_adjusted','pending',delta,wallet.pending_balance,actor.pk):
            raise RuntimeError('pending delta ledger differs from preview')
