"""Profile-scoped removal. No delete, account ban, money or notification writes."""
from django.db.models import Q
from django.utils import timezone
from apps.accounts.models import ClientProfile
from apps.accounts.player_eligibility import effective_player
from apps.players.models import Player, PlayerServiceListing
from apps.orders.models import Order
from .audit import execute_operation, strict_uuid
from .audit_views import operation_data
from .http import ConsoleError, api_endpoint, body, ok

PERMISSION = 'staff_console.remove_players'


def intent(data):
    ids = data.get('profile_ids')
    if not isinstance(ids, list) or not 1 <= len(ids) <= 30 or any(type(pk) is not int or not 0 < pk <= 9223372036854775807 for pk in ids) or len(set(ids)) != len(ids):
        raise ConsoleError('invalid_targets', '请提供1至30个不重复的准确客户资料ID')
    if data.get('action') not in ('remove', 'restore'):
        raise ConsoleError('invalid_action', '仅支持移除或解除本次移除')
    reason = data.get('reason')
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise ConsoleError('invalid_reason', '请填写原因（最多2000字）')
    refs = data.get('restore_operations', {})
    if not isinstance(refs, dict) or set(refs) - {str(pk) for pk in ids}:
        raise ConsoleError('invalid_reference', '解除时须引用各人的原移除操作号')
    if data['action'] == 'restore':
        if set(refs) != {str(pk) for pk in ids}:
            raise ConsoleError('invalid_reference', '解除时须引用各人的原移除操作号')
        refs = {key: str(strict_uuid(value)) for key, value in refs.items()}
    elif refs:
        raise ConsoleError('invalid_reference', '移除不能携带解除引用')
    return {'profile_ids': sorted(ids), 'action': data['action'], 'restore_operations': refs}, reason


def unsettled(player):
    if not player:
        return {'wallet': None, 'pending_wages': 0, 'open_withdrawals': 0, 'pending_gifts': 0, 'pending_patronage': 0}
    from apps.earnings.models import PlayerWallet, PlayerEarning, Withdrawal
    from apps.gifts.models import GiftPurchase
    from apps.patronage.models import PatronagePurchase
    wallet = PlayerWallet.objects.filter(player=player).values('pending_balance', 'available_balance', 'withdrawing_balance', 'withdrawn_total', 'debt_balance').first()
    return {'wallet': {key: str(value) for key, value in wallet.items()} if wallet else None,
        'pending_wages': PlayerEarning.objects.filter(player=player, status__in=['pending', 'frozen']).count(),
        'open_withdrawals': Withdrawal.objects.filter(player=player, status__in=['pending_review', 'pending_payment', 'failed']).count(),
        'pending_gifts': GiftPurchase.objects.filter(recipient=player, status__in=['processing', 'unknown']).count(),
        'pending_patronage': PatronagePurchase.objects.filter(player=player, payment_status__in=['created', 'processing', 'unknown']).count()}


def snapshot(profile):
    player = Player.objects.filter(user_id=profile.user_id).first()
    orders = Order.objects.filter(Q(order_players__player=player) | Q(target_player=player)).exclude(status__in=[Order.STATUS_COMPLETED, Order.STATUS_CANCELLED]).distinct() if player else Order.objects.none()
    return {'profile_id': profile.pk, 'user_id': profile.user_id, 'nickname': profile.nickname,
            'player_id': player.pk if player else None, 'account_status': profile.account_status,
            'effective_player': effective_player(profile), 'removal_reason': profile.player_removal_reason,
            'open_order_nos': list(orders.order_by('pk').values_list('order_no', flat=True)),
            'unsettled': unsettled(player),
            'impact': '仅退出新陪玩业务；普通客户、历史订单、钱包、工资与结算保留。解除不自动恢复档案、上线或商品。'}


def apply_target(profile, *, action, reason, reference, operation):
    if action == 'remove':
        if profile.player_removed:
            raise ConsoleError('already_removed', '已移除，请查看原操作号')
        profile.player_removed = True
        profile.player_removal_operation_id = operation.pk
        profile.player_removal_reason = reason
        profile.player_removal_review_after = timezone.now()
        profile.player_status = 'none'  # Current marker only; applications stay historical.
        Player.objects.filter(user_id=profile.user_id).update(status='disabled', is_online=False, presence_seen_at=None,
            can_accept_orders=False, can_be_designated=False, is_publicly_visible=False)
        PlayerServiceListing.objects.filter(player__user_id=profile.user_id).update(status='offline', is_available=False)
    else:
        if not profile.player_removed or str(profile.player_removal_operation_id) != reference:
            raise ConsoleError('restriction_changed', '当前移除决定与引用不一致，请重新预览')
        profile.player_removed = False
        # Retain original reference/cutoff/reason for explicit audit and re-review.
    profile.save(_player_removal_write=True, update_fields=['player_removed', 'player_removal_operation_id', 'player_removal_reason', 'player_removal_review_after', 'player_status', 'updated_at'])


def submit_removal(*, actor, operation_id, data):
    payload, reason = intent(data)
    def callback(operation):
        before, after, results = [], [], []
        # execute_operation already owns opening -> actor locks; reserve target
        # profiles ascending, then players. New business rechecks these rows.
        profiles = {p.pk: p for p in ClientProfile.objects.select_for_update().filter(pk__in=payload['profile_ids']).order_by('pk')}
        list(Player.objects.select_for_update().filter(user_id__in=[p.user_id for p in profiles.values()]).order_by('pk'))
        for pk in payload['profile_ids']:
            profile = profiles.get(pk)
            if not profile:
                results.append({'profile_id': pk, 'status': 'failed', 'code': 'profile_not_found'})
                continue
            before.append(snapshot(profile))
            try:
                apply_target(profile, action=payload['action'], reason=reason,
                    reference=payload['restore_operations'].get(str(pk)), operation=operation)
            except ConsoleError as exc:
                results.append({'profile_id': pk, 'status': 'failed', 'code': exc.code, 'message': exc.message})
            else:
                results.append({'profile_id': pk, 'status': 'applied', 'effective_player': effective_player(profile)})
            after.append(snapshot(profile))
        return {'before': {'profiles': before}, 'after': {'profiles': after},
                'result': {'results': results, 'all_applied': all(row['status'] == 'applied' for row in results)}}
    return execute_operation(actor=actor, operation_id=operation_id, action='players.' + payload['action'],
        target_type='client_profiles', target_id=str(payload['profile_ids'][0]) if len(payload['profile_ids']) == 1 else 'batch',
        payload=payload, reason=reason, callback=callback)


@api_endpoint(PERMISSION, ['GET'])
def search(request):
    query = request.GET.get('q', '').strip()
    qs = ClientProfile.objects.select_related('user')
    if query.isdecimal():
        qs = qs.filter(Q(pk=query) | Q(user_id=query))
    elif query:
        qs = qs.filter(nickname=query)
    else:
        return ok({'results': []})
    return ok({'results': [snapshot(p) for p in qs.order_by('pk')[:30]]})


@api_endpoint(PERMISSION, ['POST'])
def preview(request):
    payload, _ = intent(body(request))
    profiles = {p.pk: p for p in ClientProfile.objects.filter(pk__in=payload['profile_ids']).select_related('user')}
    return ok({'results': [snapshot(profiles[pk]) if pk in profiles else {'profile_id': pk, 'status': 'not_found'} for pk in payload['profile_ids']], 'action': payload['action']})


@api_endpoint(PERMISSION, ['POST'])
def action(request):
    data = body(request)
    operation, replayed = submit_removal(actor=request.user, operation_id=data.get('operation_id'), data=data)
    return ok({**operation_data(operation), 'replayed': replayed})
