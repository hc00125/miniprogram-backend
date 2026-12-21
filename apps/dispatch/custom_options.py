"""Read-only real configuration and account selectors for custom dispatch."""
from django.core.paginator import Paginator
from django.db.models import Q
from apps.catalog.models import GameService,PackageGroup,Package,PlayerType
from apps.players.models import Player
from .custom import SCHEMA,maximum_amount,player_error
from apps.common.money import money

def options():
    games=GameService.objects.filter(is_active=True).order_by('sort_order','pk')
    groups=PackageGroup.objects.filter(is_active=True,game_service__is_active=True).order_by('sort_order','pk')
    templates=[]
    for p in Package.objects.filter(is_active=True,is_custom=False,selling_mode=Package.SELLING_MODE_PUBLIC,group__is_active=True,group__game_service__is_active=True).select_related('group').prefetch_related('specs').order_by('pk'):
        unit='order' if p.product_type=='guarantee' else 'hour'
        templates.append(dict(id=p.pk,name=p.name,game_service_id=p.group.game_service_id,group_id=p.group_id,product_type=p.product_type,billing_unit=unit,unit_price_yuan=format(money(p.base_price),'.2f'),required_players=p.player_count,commission_rate=format(p.commission_rate,'.2f'),service_content=p.description or '',specs=[dict(id=s.pk,name=s.name,unit_price_yuan=format(money(s.price),'.2f'),commission_rate=format(s.commission_rate,'.2f'),service_content=s.description or '') for s in p.specs.all() if s.is_active]))
    return dict(schema_version=SCHEMA,game_services=[dict(id=g.pk,name=g.name) for g in games],groups=[dict(id=g.pk,name=g.name,game_service_id=g.game_service_id) for g in groups],product_types=[dict(value=value,label=label,billing_unit='order' if value=='guarantee' else 'hour') for value,label in Package.PRODUCT_TYPE_CHOICES],player_types=list(PlayerType.objects.filter(is_active=True).order_by('priority','pk').values('id','name','priority')),limits=dict(player_counts=[1,2,3],min_hours=1,max_hours=24,name_max_length=80,content_max_length=300,receipt_note_max_length=200,price_decimal_places=2,commission_decimal_places=2,max_total_amount_yuan=format(maximum_amount(),'.2f')),templates=templates)

def players(params):
    from apps.orders.models import OrderPlayer
    from apps.orders.designations import ACTIVE_PLAYER_ORDER_STATUSES
    qs=Player.objects.filter(status=Player.STATUS_APPROVED).select_related('user','player_type').order_by('pk')
    term=params.get('q','').strip()[:100]
    if term:qs=qs.filter(name__icontains=term)
    page=Paginator(qs,25).get_page(params.get('page','1'))
    results=[]
    for p in page:
        reason=player_error(p)
        if not reason and OrderPlayer.objects.filter(player=p,order__order_type='normal',order__status__in=ACTIVE_PLAYER_ORDER_STATUSES).exists():reason='已有进行中的订单'
        results.append(dict(id=p.pk,name=p.name,type_id=p.player_type_id,type_name=p.player_type.name if p.player_type_id else '',available=not bool(reason),unavailable_reason=reason))
    return dict(results=results,page=page.number,pages=page.paginator.num_pages,count=page.paginator.count)
