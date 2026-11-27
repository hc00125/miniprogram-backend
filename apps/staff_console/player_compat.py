"""Staff compatibility with deployed Player schema (no archive feature)."""
from django.core.exceptions import FieldDoesNotExist
from rest_framework.exceptions import ValidationError
from apps.players.models import Player


def supports_archive():
    try:
        Player._meta.get_field('is_archived')
    except FieldDoesNotExist:
        return False
    return True


def is_archived(player):
    return player.is_archived if supports_archive() else False


def available_players():
    qs = Player.objects.exclude(user__client_profile__player_removed=True)
    return qs.filter(is_archived=False) if supports_archive() else qs


def ensure_new_business(player_ids):
    if supports_archive():
        from apps.players.archive import ensure_new_business as archive_guard
        return archive_guard(player_ids)
    from django.db import connection
    ids = sorted({int(pk) for pk in player_ids if pk})
    qs = Player.objects.filter(pk__in=ids).order_by('pk')
    if connection.in_atomic_block:
        qs = qs.select_for_update()
    players = list(qs)
    if len(players) != len(ids):
        raise ValidationError({'code': 'PLAYER_ARCHIVED', 'detail': '该陪玩已离开，不能接收新业务'})
    from apps.accounts.player_eligibility import ensure_player_eligible
    for player in players:
        ensure_player_eligible(player)
    return players
