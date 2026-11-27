"""Staff offline listing order; signed stateless quotes work across workers."""
from decimal import Decimal
from django.core import signing
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from apps.catalog.models import Package, PackageSpec
from apps.players.models import PlayerServiceListing
from apps.orders.models import Order
from apps.orders.kook_notifications import order_event_boundary
from .models import Customer, DispatchReceipt, TargetedDispatch
from .services import customer_reference, digest, conflict, money
from apps.common.gift_opening import gift_opening_write
from apps.orders.listing_eligibility import validate_listing, locked_listing

SALT='staff-targeted-quote-v1'
FIELDS=('customer_ref','listing_id','hours','game_id','boss_note')

def quote_snapshot(data, actor):
    customer=customer_reference(data['customer_ref'],actor)
    listing=PlayerServiceListing.objects.select_related('player','spec__package').filter(pk=data['listing_id']).first()
    if not listing or listing.status!='approved' or not listing.is_available:
        raise ValidationError({'detail':'该上架服务当前不可预约'})
    spec=listing.spec;package=spec.package;player=listing.player
    validate_listing(listing)
    if package.owner_player_id or package.selling_mode!=Package.SELLING_MODE_PUBLIC or package.player_count!=1 or package.product_type!=Package.PRODUCT_TYPE_NORMAL or package.is_custom or not package.is_active or not spec.is_active:
        raise ValidationError({'detail':'请选择有效单人平台普通服务规格'})
    if player.status!='approved' or not player.is_online or not player.can_accept_orders or not player.can_be_designated:
        raise ValidationError({'detail':'该陪玩当前不可接受指定服务'})
    price=money(spec.price);amount=money(price*data['hours'])
    if not Decimal('0')<amount<=Decimal('9999999999.99'):
        raise ValidationError({'detail':'服务价格无效'})
    return {'actor_id':actor.pk,'request':{k:data[k] for k in FIELDS},'boss_user_id':customer.user_id,
        'listing_id':listing.pk,'player_id':player.pk,'player_name':player.name,'package_id':package.pk,'package_name':package.name,
        'spec_id':spec.pk,'spec_name':spec.name,'unit_price_yuan':str(price),'total_amount_yuan':str(amount),
        'description':listing.custom_description,'commission_rate':str(spec.commission_rate)}

@gift_opening_write()
def quote(data,actor):
    snapshot=quote_snapshot(data,actor)
    return dict(snapshot,quote_version=signing.dumps(snapshot,salt=SALT,compress=True),expires_in=300,required_players=1)

@transaction.atomic
@order_event_boundary
def create(data,actor):
    # UUID/advisory/actor authorization are owned by the actual console audit.
    # Legacy dispatch holds Customer before automatic expiry takes opening.
    # Yield here, not at the Order's deferred FK check (also for user:<id>).
    # NO KEY UPDATE retains FK KEY SHARE compatibility; only this new path
    # opts into NOWAIT, which the HTTP adapter translates after full rollback.
    kind, number = data['customer_ref'].split(':')
    lookup = {'pk': int(number)} if kind == 'customer' else {'user_id': int(number)}
    Customer.objects.select_for_update(no_key=True, nowait=True).filter(**lookup).first()
    customer=customer_reference(data['customer_ref'],actor,create=True,no_key=True)
    listing=locked_listing(data['listing_id'])
    current=quote_snapshot(data,actor)
    try:
        previous=signing.loads(data['quote_version'],salt=SALT,max_age=300)
    except signing.BadSignature:
        conflict('报价失效，请重新核价和确认线下收款')
    if previous!=current:
        conflict('商品或派单内容已变化，请重新核价和确认线下收款')
    from apps.orders.listing_orders import create_listing_order
    from apps.orders.designations import create_targeted_designation
    payload={'package_id':current['package_id'],'spec_id':current['spec_id'],'quantity':data['hours'],
        'boss_wechat':'customer:'+str(customer.pk),'game_id':data['game_id'],'boss_note':data['boss_note']}
    order=create_listing_order(payload,listing.pk,customer.user,source_context={
        'source':Order.SOURCE_STAFF,'customer':customer,'created_by':actor,'paid':True,
        'payment_method':'staff_offline','payment_confirmed_by':actor,'payment_confirmed_at':timezone.now()})
    if money(order.total_amount)!=money(current['total_amount_yuan']):conflict('订单金额与报价不一致')
    DispatchReceipt.objects.create(order=order,request_key=data['request_key'],request_digest=digest(data),
        received_amount=order.total_amount,receipt_note=data['receipt_note'],created_by=actor)
    TargetedDispatch.objects.create(order=order,listing=listing,snapshot=current)
    create_targeted_designation(order)
    return order
