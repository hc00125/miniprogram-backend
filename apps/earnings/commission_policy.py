"""Approved ordinary-service commission. No gift/patronage/surcharge callers."""
from decimal import Decimal

POLICY = 'standard25-mini16-v1'
# Stable catalog IDs: 技术陪=2, 娱乐陪=10. Display-name edits must not
# change financial policy; other IDs never inherit the mini discount by name.
MINI_PLAYER_TYPE_IDS = frozenset((2, 10))


def ordinary_rate(order, player):
    package = order.package
    ordinary = package.product_type == 'normal' and not package.requires_escort_qualification
    return Decimal('16.00') if ordinary and player.player_type_id in MINI_PLAYER_TYPE_IDS else Decimal('25.00')
