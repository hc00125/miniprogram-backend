"""Staff-only, read-only purchase preview using the existing settlement math."""
from decimal import Decimal, InvalidOperation

from django.conf import settings
from rest_framework.exceptions import ValidationError

from apps.catalog.models import Package, PackageSpec
from apps.earnings.commission_policy import PRODUCT_POLICY, common_rate, purchase_rate, source_snapshot
from apps.earnings.settlements import split_money
from apps.earnings.wallet import qmoney

SCHEMA_VERSION = 'staff-catalog-commission-v1'


def catalog_preview(data, total_amount, required_players):
    package = Package.objects.get(pk=data['package_id'])
    # Other products retain their original policy and flow; this is not a wage
    # engine change or a new commission rule for escort/guarantee products.
    if package.product_type != Package.PRODUCT_TYPE_NORMAL or package.requires_escort_qualification:
        return {'settlement_preview_applicability': 'not_applicable'}, []
    spec = None
    if data.get('spec_id'):
        spec = PackageSpec.objects.filter(pk=data['spec_id'], package=package, is_active=True).first()
        if spec is None:
            raise ValidationError({'detail': '购买规格已变化，请重新核价'})
    try:
        rate = purchase_rate(package, spec)
        if not rate.is_finite() or not 0 <= rate <= 100 or rate != qmoney(rate):
            raise ValueError('invalid purchase rate')
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError({'detail': '购买抽成配置不可用，请联系管理员核对'}) from exc
    if required_players <= 0 or required_players != package.player_count:
        raise ValidationError({'detail': '购买名额与商品配置不一致，请重新核价'})
    sources = [source_snapshot(package, spec, player_id=None,
        type_id=spec.required_player_type_id if spec else None) for _ in range(required_players)]
    return purchase_preview(package.name, spec.name if spec else '', total_amount, sources), sources


def purchase_preview(package_name, spec_name, total_amount, sources):
    """Render a proven purchase snapshot without reading today's catalogue."""
    required_players = len(sources)
    gross = qmoney(Decimal(str(total_amount)) * Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE)))
    slots = []
    for index, (source, amount) in enumerate(zip(sources, split_money(gross, required_players)), 1):
        amount = qmoney(amount)
        commission = qmoney(amount * Decimal(source['rate']) / 100)
        slots.append({'slot_index': index, 'package_id': source['package_id'],
            'spec_id': source['spec_id'], 'spec_name': spec_name,
            'player_id': None, 'player_name': '公开名额' + str(index),
            'commission_rate': format(Decimal(source['rate']), '.2f'),
            'gross_fish': format(amount, '.2f'), 'commission_fish': format(commission, '.2f'),
            'net_fish': format(qmoney(amount - commission), '.2f')})
    commission = sum((Decimal(slot['commission_fish']) for slot in slots), Decimal('0'))
    return {'purchase_summary': {'package_name': package_name, 'spec_name': spec_name},
        'settlement_preview': {'schema_version': SCHEMA_VERSION, 'policy': PRODUCT_POLICY,
            'gross_fish': format(gross, '.2f'), 'commission_fish': format(commission, '.2f'),
            'net_fish': format(qmoney(gross - commission), '.2f'), 'slots': slots,
            'allocation_note': '按公开名额预估，未接满员，不代表已发工资；按原顺序分配尾差。'}}


def created_purchase_matches(order, quote, sources):
    """Check persisted identities, not only an in-memory amount from creation."""
    order.refresh_from_db()
    if not sources:
        return True  # legacy non-ordinary policy is deliberately unchanged
    summary = quote['purchase_summary']
    return (order.commission_policy == PRODUCT_POLICY
        and order.commission_sources_snapshot == sources
        and order.commission_rate_snapshot == common_rate(sources)
        and order.package_id == sources[0]['package_id']
        and order.spec_id == sources[0]['spec_id']
        and order.required_players == len(sources)
        and order.package_name_snapshot == summary['package_name']
        and (order.spec_name_snapshot or '') == summary['spec_name'])
