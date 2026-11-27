"""Current player identity, independent of historical application decisions."""
from rest_framework.exceptions import PermissionDenied
from .models import ClientProfile


def effective_player(profile):
    player = getattr(profile.user, 'player_profile', None)
    if profile.player_removed:
        state = 'removed'
    elif player and player.status == 'approved' and (not profile.player_removal_review_after or profile.player_status == 'approved'):
        state = 'approved'
    elif player:
        state = 'inactive'
    elif profile.player_status == 'pending':
        state = 'pending'
    elif profile.player_status == 'rejected':
        state = 'rejected'
    else:
        state = 'none'
    return {'state': state, 'eligible': state == 'approved', 'removed': profile.player_removed,
            'player_id': player.pk if player else None,
            'removal_operation_id': str(profile.player_removal_operation_id) if profile.player_removal_operation_id else None}


def player_is_eligible(player):
    if not player or player.status != 'approved':
        return False
    # Fetch current state, never trust a caller's pre-removal related-object cache.
    profile = ClientProfile.objects.filter(user_id=player.user_id).first() if player.user_id else None
    return not profile or effective_player(profile)['eligible']


def ensure_player_eligible(player):
    if not player_is_eligible(player):
        raise PermissionDenied({'code': 'PLAYER_REMOVED_OR_INACTIVE', 'detail': '陪玩资格已移除或尚未重新审核，不能开展新陪玩业务'})


def ensure_can_apply(user):
    profile = ClientProfile.objects.filter(user_id=user.pk).first()
    if profile and profile.player_removed:
        raise PermissionDenied({'code': 'PLAYER_REMOVED', 'detail': '陪玩资格已移除，请联系客服；普通客户身份不受影响'})

