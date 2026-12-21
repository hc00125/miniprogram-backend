"""Purchased catalog commission. No gift/patronage/surcharge callers."""
from decimal import Decimal

POLICY = 'standard25-mini16-v1'
PRODUCT_POLICY = 'product-spec-v1'
SNAPSHOT_POLICIES = (POLICY, PRODUCT_POLICY)


def purchase_rate(package, spec=None):
    rate = (spec if spec is not None else package).commission_rate
    return Decimal('25.00') if rate is None or rate == '' else Decimal(str(rate))

# Stable catalog IDs: 技术陪=2, 娱乐陪=10. Display-name edits must not
# change financial policy; other IDs never inherit the mini discount by name.
MINI_PLAYER_TYPE_IDS = frozenset((2, 10))


def common_rate(sources):
    """Return a scalar only when the purchased sources genuinely share it."""
    rates = {Decimal(row['rate']) for row in sources}
    return rates.pop() if len(rates) == 1 else None


def source_snapshot(package, spec=None, **identity):
    return dict(package_id=package.pk, spec_id=spec.pk if spec else None,
                rate=str(purchase_rate(package, spec)), **identity)


def freeze_order_purchase(order, spec=None):
    """Freeze existing named billing identities and public slots, never actual tier."""
    if order.commission_sources_snapshot:
        return
    sources = []
    if order.designated_players and order.fulfillment_mode == 'public':
        from apps.orders.designated_pricing import calculate_designated_pricing
        from apps.catalog.models import PackageSpec
        priced = calculate_designated_pricing(order)
        if priced is not None:
            ids = [line['effective_spec_id'] for line in priced['lines']]
            specs = PackageSpec.objects.select_related('package').in_bulk(ids)
            for line in priced['lines']:
                purchased = specs[line['effective_spec_id']]
                sources.append(source_snapshot(purchased.package, purchased,
                    player_id=line['player_id'], type_id=line['effective_billing_type_id']))
            for _ in range(priced['summary']['public_slots']):
                sources.append(source_snapshot(order.package, spec, player_id=None,
                    type_id=spec.required_player_type_id))
    if not sources:
        sources = [source_snapshot(order.package, spec, player_id=None,
            type_id=spec.required_player_type_id if spec else None)
            for _ in range(order.required_players)]
    order.commission_sources_snapshot = sources
    order.commission_rate_snapshot = common_rate(sources)


def member_purchase_source(member):
    """Match the committed slot identity; a high actual tier is not a billing key."""
    order = member.order
    if order.parent_order_id:
        original = type(member).all_objects.filter(order_id=order.parent_order_id,
            player_id=member.player_id).order_by('-is_active', '-id').first()
        if original is not None:
            return original.commission_source_index, original.commission_rate_snapshot
    sources = order.commission_sources_snapshot
    if sources and sources[0].get('kind') == 'revenue':
        return None, common_rate(sources)
    if not sources:  # v1 purchase snapshots created before source identities existed
        return None, order.commission_rate_snapshot
    used = set(order.order_players.values_list('commission_source_index', flat=True))
    # A cancelled named member may have a different replacement actor. Keep its
    # purchased identity reserved until the invitation is filled or made public.
    from apps.orders.cancellation_models import OrderReplacementState
    state = OrderReplacementState.objects.select_related('latest_cancellation', 'current_designation').filter(
        order=order, status=OrderReplacementState.STATUS_OPEN,
        mode=OrderReplacementState.MODE_TARGETED).first()
    record = state.latest_cancellation if state else None
    if record is not None and record.commission_source_index is not None and record.commission_rate_snapshot is not None:
        index = record.commission_source_index
        if index not in used:
            if state.current_designation_id and state.current_designation.player_id == member.player_id:
                return index, record.commission_rate_snapshot
            used.add(index)
    available = [(index, row) for index, row in enumerate(sources) if index not in used]
    named = [(i, row) for i, row in available if row.get('player_id') == member.player_id]
    public = [(i, row) for i, row in available if row.get('player_id') is None]
    # If an existing invitation was released, its purchased slot becomes public;
    # retain its financial identity rather than re-reading catalog/current level.
    reserved = set(order.designations.filter(status__in=['pending', 'accepted']).values_list('player_id', flat=True))
    released = [(i, row) for i, row in available if row.get('player_id') not in reserved]
    candidates = named or public or released
    if not candidates and order.commission_rate_snapshot is not None:
        # Existing internal/history writers can resize a homogeneous order or
        # append a cancelled member. No new membership gate belongs in pricing.
        return None, order.commission_rate_snapshot
    if not candidates:
        from rest_framework.exceptions import ValidationError
        raise ValidationError({'detail': '购买名额已占满，请刷新阵容'})
    index, row = candidates[0]
    return index, Decimal(row['rate'])


def ordinary_rate(order, player):
    package = order.package
    ordinary = package.product_type == 'normal' and not package.requires_escort_qualification
    return Decimal('16.00') if ordinary and player.player_type_id in MINI_PLAYER_TYPE_IDS else Decimal('25.00')


def revenue_sources(order):
    sources = order.commission_sources_snapshot
    return sources if sources and sources[0].get('kind') == 'revenue' else []


def commission_for_sources(gross, sources):
    """Charge each bought revenue component separately, cent-exact.

    This does not choose an average rate. The original equal gross shares stay
    unchanged; only each share's purchased-source components determine its fee.
    """
    from .staff_settlements import allocate_seconds
    from .wallet import qmoney
    amounts = allocate_seconds(gross, [int(Decimal(row['amount']) * 100) for row in sources])
    components = []
    for source, amount in zip(sources, amounts):
        commission = qmoney(amount * Decimal(source['rate']) / 100)
        components.append(dict(source, gross=str(qmoney(amount)), commission=str(commission)))
    return sum((Decimal(row['commission']) for row in components), Decimal('0')), components


def segment_purchase_sources(order):
    from .models import OrderCommissionOverride
    if order.commission_policy != PRODUCT_POLICY or OrderCommissionOverride.objects.filter(order=order).exists():
        return []
    sources = revenue_sources(order)
    return sources if sources and common_rate(sources) is None else []


def has_purchase_commission(member):
    return member.commission_rate_snapshot is not None or bool(member.order.commission_policy == PRODUCT_POLICY and revenue_sources(member.order))
