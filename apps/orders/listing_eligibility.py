"""Shared listing purchase / native invitation eligibility, not a staff bypass."""
from contextlib import contextmanager
from django.contrib.auth import get_user_model
from django.db import OperationalError
from rest_framework.exceptions import APIException, ValidationError
from apps.accounts.access import account_restriction_payload
from apps.accounts.models import ClientProfile
from apps.catalog.models import Package, PackageSpec, PlayerType
from apps.players.models import Player, PlayerServiceListing
from apps.orders.discipline import discipline_block_reason


@contextmanager
def reservation_retry():
    """HTTP adapter only: wrap the COMPLETE atomic service, never its body.

    A legacy User.save can hold User before its post-save opening hook. New
    opening-first callers must yield on that row, releasing their whole
    transaction before replying. Do not translate unrelated DB failures.
    """
    try:
        yield
    except OperationalError as exc:
        cause = exc.__cause__
        if (getattr(cause, 'pgcode', None) or getattr(cause, 'sqlstate', None)) != '55P03':
            raise
        retry = APIException({'code': 'eligibility_busy',
            'detail': '账号资格正在变更，本次请求已回滚；请保留原操作号和原请求，查询原操作后按原键重试。'})
        retry.status_code = 423
        raise retry from exc


def reserve_player_user(player_id):
    user_id=Player.objects.filter(pk=player_id).values_list('user_id',flat=True).first()
    if user_id:
        get_user_model().objects.select_for_update(no_key=True, nowait=True).get(pk=user_id)


def locked_player(player_id):
    player=Player.objects.select_for_update(no_key=True).get(pk=player_id)
    if player.user_id:
        list(ClientProfile.objects.select_for_update(no_key=True).filter(user_id=player.user_id))
    list(PlayerType.objects.select_for_update(no_key=True).filter(pk__in=[player.player_type_id,player.minimum_designated_player_type_id]).order_by('pk'))
    return Player.objects.select_related('user__client_profile','player_type','minimum_designated_player_type').get(pk=player_id)


def eligibility_error(player,spec=None):
    from apps.accounts.player_eligibility import player_is_eligible
    if not player_is_eligible(player):
        return '陪玩资格已移除或尚未重新审核'
    if player.user_id and (not player.user.is_active or account_restriction_payload(player.user)):
        return '该陪玩师账户当前不可预约'
    if player.status!=Player.STATUS_APPROVED or not player.can_accept_orders or not player.can_be_designated:
        return '该陪玩师当前未开放接单或指定权限'
    if not player.is_online:return '该陪玩师当前离线，暂不可指定'
    reason=discipline_block_reason(player)
    if reason:return reason
    if spec:
        required=spec.required_player_type
        billing=player.designated_billing_type
        if required and (not billing or billing.priority<required.priority):return '陪玩等级未达到规格门槛'
        if spec.package.requires_escort_qualification:
            from apps.players.escort_qualification import player_has_approved_escort_qualification
            if not player_has_approved_escort_qualification(player):return '陪玩当前没有有效护航资格'
    return ''


def validate_listing(listing):
    if not listing or listing.status!='approved' or not listing.is_available:
        raise ValidationError({'detail':'陪玩师服务未审核通过或当前不可预约'})
    spec=listing.spec;package=spec.package
    if (not spec.is_active or not package.is_active or package.owner_player_id or package.is_custom
            or package.selling_mode!=Package.SELLING_MODE_PUBLIC or package.player_count!=1
            or package.product_type==Package.PRODUCT_TYPE_GUARANTEE):
        raise ValidationError({'detail':'上架服务不再是有效单人平台规格'})
    reason=eligibility_error(listing.player,spec)
    if reason:raise ValidationError({'detail':reason})


def locked_listing(listing_id):
    # Caller holds opening advisory BEFORE User/Player/listing rows. Initial ids
    # are only lock hints; reject a changed binding instead of locking backwards.
    hint=PlayerServiceListing.objects.filter(pk=listing_id).values('player_id','spec_id','spec__package_id').first()
    if not hint:raise ValidationError({'detail':'上架服务不存在'})
    reserve_player_user(hint['player_id'])
    player=locked_player(hint['player_id'])
    listing=PlayerServiceListing.objects.select_for_update().get(pk=listing_id)
    if (listing.player_id,listing.spec_id)!=(hint['player_id'],hint['spec_id']):
        raise ValidationError({'detail':'上架绑定已变化，请重新核价'})
    Package.objects.select_for_update(no_key=True).get(pk=hint['spec__package_id'])
    spec=PackageSpec.objects.select_for_update(no_key=True).get(pk=listing.spec_id)
    if spec.package_id!=hint['spec__package_id']:raise ValidationError({'detail':'规格商品已变化'})
    if spec.required_player_type_id:
        PlayerType.objects.select_for_update(no_key=True).get(pk=spec.required_player_type_id)
    listing=PlayerServiceListing.objects.select_related('spec__package','spec__required_player_type').get(pk=listing_id)
    listing.player=player
    validate_listing(listing)
    return listing
