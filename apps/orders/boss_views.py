from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch, F, Q
from django.utils import timezone
from .kook_notifications import order_event_boundary
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError

from apps.catalog.models import Addon, Package, PackageGroup, PackageImage, PackageSpec, PlayerType
from apps.catalog.serializers import AddonSerializer, PackageGroupSerializer, PackageSerializer, PlayerTypeSerializer
from apps.common.money import money
from apps.orders.models import CartItem, Order, OrderItem, OrderStatusLog, Rating
from apps.orders.renewals import create_renewal_order, finalize_paid_renewal
from apps.orders.serializers import (
    BossOrderDetailSerializer,
    BossOrderListSerializer,
    CartItemCreateSerializer,
    CartItemQuantitySerializer,
    CartItemSerializer,
    OrderCreateSerializer,
    OrderRenewalCreateSerializer,
    RatingCreateSerializer,
)
from apps.orders.services import cancel_order as cancel_order_service, create_order as create_order_service, pause_order, resume_order
from apps.payments.services import close_unpaid_payments_for_order
from apps.players.models import Player


def order_items_prefetch():
    return Prefetch(
        'items',
        queryset=OrderItem.objects.select_related('package', 'spec').order_by('sort_order', 'id'),
        to_attr='prefetched_items',
    )


def renewal_orders_prefetch():
    return Prefetch(
        'renewal_orders',
        queryset=Order.objects.select_related('parent_order').order_by('renewal_index', 'id'),
        to_attr='prefetched_renewal_orders',
    )


def is_admin_user(user):
    return bool(user and getattr(user, 'is_authenticated', False) and getattr(user, 'is_staff', False))


def can_access_order(order, user):
    if is_admin_user(user):
        return True
    return bool(user and getattr(user, 'is_authenticated', False) and order.boss_user_id == user.id)


def forbidden_response():
    return Response({'detail': '无权操作该订单'}, status=status.HTTP_403_FORBIDDEN)


def get_order_or_response(order_no):
    order = (
        Order.objects
        .filter(order_no=order_no)
        .select_related('package', 'addon', 'boss_user', 'parent_order')
        .prefetch_related(
            'order_players__player__player_type',
            order_items_prefetch(),
            renewal_orders_prefetch(),
        )
        .first()
    )
    if not order:
        return None, Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    return order, None


@api_view(['GET'])
@permission_classes([AllowAny])
def packages(request):
    qs = Package.objects.filter(
        is_active=True,
        selling_mode=Package.SELLING_MODE_PUBLIC,
    ).select_related('group', 'group__game_service').prefetch_related(
        Prefetch(
            'specs',
            queryset=PackageSpec.objects.filter(is_active=True).order_by('sort_order', 'id'),
            to_attr='active_specs',
        ),
        Prefetch(
            'images',
            queryset=PackageImage.objects.filter(is_active=True).order_by('image_type', 'sort_order', 'id'),
            to_attr='active_images',
        ),
    )
    return Response(PackageSerializer(qs, many=True, context={'request': request}).data)


@api_view(['GET'])
@permission_classes([AllowAny])
def package_groups(request):
    qs = PackageGroup.objects.filter(is_active=True).order_by('sort_order', 'id')
    return Response(PackageGroupSerializer(qs, many=True).data)


@api_view(['GET'])
@permission_classes([AllowAny])
def addons(request):
    qs = Addon.objects.filter(is_active=True).order_by('priority', 'id')
    return Response(AddonSerializer(qs, many=True).data)


@api_view(['GET'])
@permission_classes([AllowAny])
def player_types(request):
    qs = PlayerType.objects.filter(is_active=True).order_by('priority', 'id')
    return Response(PlayerTypeSerializer(qs, many=True).data)


@api_view(['GET'])
@permission_classes([AllowAny])
def online_players(request):
    active_orders = Order.objects.filter(
        order_players__player=OuterRef('pk'),
        status=Order.STATUS_IN_PROGRESS,
        order_type=Order.ORDER_TYPE_NORMAL,
    )
    players = Player.objects.filter(is_online=True).select_related('player_type').annotate(
        has_active_order=Exists(active_orders),
    )
    result = []
    for player in players:
        result.append({
            'id': player.id,
            'name': player.name,
            'type_id': player.player_type_id,
            'type_name': player.player_type.name,
            'price_extra': player.player_type.price_extra or 0,
            'avg_rating': player.avg_rating,
            'total_orders': player.total_orders,
            'status': '接单中' if player.has_active_order else '在线',
        })
    return Response(result)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def order_by_key(request):
    from django.shortcuts import get_object_or_404
    from .surcharge_models import OrderCheckout
    from .checkout import checkout_data
    item = get_object_or_404(OrderCheckout.objects.select_related('order'), boss=request.user,
        idempotency_key=request.query_params.get('idempotency_key', ''))
    return Response({'order_no': item.order.order_no, 'status': item.order.status,
                     'checkout': checkout_data(item.order)})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def quote_order(request):
    from .checkout import quote_order as quote
    serializer = OrderCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(quote(serializer.validated_data))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def create_order(request):
    serializer = OrderCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    order = create_order_service(serializer.validated_data, request.user)
    from .checkout import checkout_data
    payload = {
        'order_no': order.order_no,
        'status': order.status,
        'total_price': order.total_amount,
        'message': '订单已创建，请确认原单与加价总额后付款' if hasattr(order, 'checkout') else '订单已自动派发到抢单大厅，等待陪玩接单',
    }
    checkout = checkout_data(order)
    if checkout is not None:
        payload['checkout'] = checkout
    return Response(payload)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def create_renewal(request, order_no):
    serializer = OrderRenewalCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    renewal, created = create_renewal_order(
        order_no,
        request.user,
        serializer.validated_data['units'],
    )
    return Response({
        'order_no': renewal.order_no,
        'parent_order_no': renewal.parent_order.order_no,
        'renewal_index': renewal.renewal_index,
        'booked_hours': renewal.booked_hours,
        'total_amount': renewal.total_amount,
        'status': renewal.status,
        'created': created,
        'message': '续单已创建，请完成付款' if created else '已有待支付续单，请先完成付款',
    }, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def order_detail(request, order_no):
    order, error_response = get_order_or_response(order_no)
    if error_response:
        return error_response
    if not can_access_order(order, request.user):
        return forbidden_response()
    return Response(BossOrderDetailSerializer(order).data)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def boss_orders(request, boss_wechat):
    filters = {'order_type': Order.ORDER_TYPE_NORMAL}
    if is_admin_user(request.user):
        filters['boss_wechat'] = boss_wechat
    else:
        filters['boss_user'] = request.user
    qs = (
        Order.objects
        .filter(**filters)
        .select_related('package')
        .prefetch_related(order_items_prefetch(), renewal_orders_prefetch())
        .order_by('-created_at')[:20]
    )
    return Response(BossOrderListSerializer(qs, many=True).data)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def my_orders(request):
    qs = (
        Order.objects
        .filter(boss_user=request.user, order_type=Order.ORDER_TYPE_NORMAL)
        .select_related('package')
        .prefetch_related(order_items_prefetch(), renewal_orders_prefetch())
        .order_by('-created_at')[:50]
    )
    return Response(BossOrderListSerializer(qs, many=True).data)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def cancel_order(request, order_no):
    order = Order.objects.filter(order_no=order_no).first()
    if order is None:
        return Response({'detail': '订单不存在'}, status=404)
    if not can_access_order(order, request.user):
        return forbidden_response()
    from .checkout_confirmation import linked_recharges, request_checkout_cancellation, CANCELLATION_KEY
    from .surcharge_models import OrderSurcharge
    linked = linked_recharges(order)
    requested = linked.filter(notify_payload__has_key=CANCELLATION_KEY).exists()
    unpaid_checkout = (not order.paid and order.status in (Order.STATUS_WAITING, Order.STATUS_PENDING_PAYMENT)
        and not order.surcharge_guarded and order.source != Order.SOURCE_STAFF)
    protected_surcharge = OrderSurcharge.objects.filter(order=order).filter(
        Q(status__in=('processing', 'unknown')) |
        Q(status__in=('paid', 'partially_refunded'), amount_diamonds__gt=F('refunded_diamonds'))
    ).exists()
    if (requested or unpaid_checkout) and not protected_surcharge and linked.exists():
        result = request_checkout_cancellation(order, request.user, request.data.get('reason') or '')
        if result:
            order.refresh_from_db()
            return Response({'message': result['detail'], 'order_no': order_no,
                'status': order.status, 'checkout_payment': result},
                status=202 if result['status'] == 'cancel_pending' else 200)
    return _cancel_order_locked(request, order_no)


@order_event_boundary
@transaction.atomic
def _cancel_order_locked(request, order_no):
    # Funds safety never depends on notification settings. Lock parent first,
    # matching surcharge prepare and lineup writers, before touching payments.
    order = Order.objects.select_for_update().filter(order_no=order_no).first()
    if order is None:
        return Response({'detail': '订单不存在'}, status=404)
    if not can_access_order(order, request.user):
        return forbidden_response()
    from .surcharge_models import OrderSurcharge
    from apps.wallet.order_spend import guard_order
    try:
        guard_order(order, cancel=True)
    except ValidationError as exc:
        return Response(exc.detail, status=409)
    if order.surcharge_guarded and not order.paid:
        from .surcharge_refunds import cancel_unpaid_checkout
        try:
            cancel_unpaid_checkout(order)
        except ValidationError as exc:
            return Response(exc.detail, status=409)
    if order.surcharge_guarded and order.paid:
        from .surcharge_refunds import cancel_checkout
        try:
            cancel_checkout(order, reason=request.data.get('reason') or '', operator=request.user)
        except ValidationError as exc:
            return Response(exc.detail, status=409)
        return Response({'message': '订单及整单加价已取消，已退款到钱包', 'order_no': order_no})
    surcharges = OrderSurcharge.objects.filter(order=order)
    if surcharges.filter(status__in=('processing', 'unknown')).exists():
        return Response({'code': 'SURCHARGE_PAYMENT_PENDING', 'detail': '加价付款待确认，不能取消'}, status=409)
    if surcharges.filter(status__in=('paid', 'partially_refunded'), amount_diamonds__gt=F('refunded_diamonds')).exists():
        return Response({'code': 'SURCHARGE_REFUND_REQUIRES_REVIEW', 'detail': '加价订单此类售后请联系客服处理'}, status=409)
    if order.status not in {Order.STATUS_WAITING, Order.STATUS_PENDING_PAYMENT}:
        return Response(
            {'detail': '已付款或已开打订单请联系管理员处理退款，不能直接取消'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    reason = request.data.get('reason')

    if order.paid:
        from apps.orders.targeted_refund_fixes import cancel_targeted_order as targeted_cancel
        from apps.payments.refund_integrity import ensure_payment_refund

        if order.fulfillment_mode == Order.FULFILLMENT_MODE_TARGETED:
            targeted_cancel(order, reason or '订单取消', request.user)
        else:
            payment = order.payments.filter(status='paid').order_by('-paid_at').first()
            if payment:
                ensure_payment_refund(payment.payment_no, payment.amount,
                                      reason=reason or '订单取消', operator=request.user)
            order.status = Order.STATUS_CANCELLED
            order.canceled_at = timezone.now()
            order.cancel_reason = reason
            order.save(update_fields=['status', 'canceled_at', 'cancel_reason'])
            OrderStatusLog.objects.create(
                order=order, from_status=order.STATUS_WAITING,
                to_status=order.status, operator=request.user,
                reason=reason or '订单取消',
            )
        return Response({'message': '订单已取消，已退款到钱包', 'order_no': order_no})

    close_unpaid_payments_for_order(order, reason=reason or '订单取消')
    cancel_order_service(order, reason, request.user)
    return Response({'message': '订单已取消', 'order_no': order_no})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def rate_player(request, order_no):
    order, error_response = get_order_or_response(order_no)
    if error_response:
        return error_response
    if not can_access_order(order, request.user):
        return forbidden_response()
    if order.order_type != Order.ORDER_TYPE_NORMAL:
        return Response({'detail': '续单不单独评价，请在原订单完成后评价'}, status=status.HTTP_400_BAD_REQUEST)
    if order.status != Order.STATUS_COMPLETED or not order.paid:
        return Response({'detail': '只能评价已完成且已支付的订单'}, status=status.HTTP_400_BAD_REQUEST)
    serializer = RatingCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    player = Player.objects.filter(id=serializer.validated_data['player_id']).first()
    if not player:
        return Response({'detail': '打手不存在'}, status=status.HTTP_404_NOT_FOUND)
    if not order.order_players.filter(player=player).exists():
        return Response({'detail': '该打手不属于此订单'}, status=status.HTTP_400_BAD_REQUEST)
    if Rating.objects.filter(order=order, player=player).exists():
        return Response({'detail': '已评价过该打手'}, status=status.HTTP_400_BAD_REQUEST)
    Rating.objects.create(order=order, player=player, rating=serializer.validated_data['rating'], comment=serializer.validated_data.get('comment'))
    ratings = Rating.objects.filter(player=player)
    player.rating_count = ratings.count()
    player.total_rating = sum(item.rating for item in ratings)
    player.save(update_fields=['rating_count', 'total_rating'])
    return Response({'message': '评价成功'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def self_confirm_payment(request, order_no):
    order, error_response = get_order_or_response(order_no)
    if error_response:
        return error_response
    if not can_access_order(order, request.user):
        return forbidden_response()
    if not is_admin_user(request.user) and not (settings.DEBUG or settings.ENABLE_MOCK_PAYMENT or settings.ENABLE_DEV_OPENID_LOGIN):
        return Response({'detail': '生产环境仅管理员可以手动确认支付'}, status=status.HTTP_403_FORBIDDEN)
    if order.status != Order.STATUS_PENDING_PAYMENT:
        return Response({'detail': '订单状态不正确'}, status=status.HTTP_400_BAD_REQUEST)

    from apps.wallet.order_spend import guard_order
    guard_order(order)
    if order.surcharge_guarded:
        return Response({'code': 'SURCHARGE_USE_COMBINED_CHECKOUT',
            'detail': '整单加价必须通过合计结算，不支持手动确认原单付款'}, status=409)
    old_status = order.status
    actual_amount = request.data.get('actual_amount')
    if actual_amount is not None and money(actual_amount) > 0:
        order.total_amount = float(money(actual_amount))
    elif not order.total_amount:
        order.total_amount = order.total_price_per_hour

    paid_at = timezone.now()
    order.paid = True
    order.payment_method = 'self_confirm'
    order.payment_confirmed_at = paid_at
    if order.order_type == Order.ORDER_TYPE_RENEWAL:
        order.save(update_fields=['total_amount', 'paid', 'payment_method', 'payment_confirmed_at'])
        order = finalize_paid_renewal(order, paid_at=paid_at, operator=request.user)
        message = '续单支付确认成功，时长已计入原订单'
    else:
        order.status = Order.STATUS_READY_TO_START
        order.save(update_fields=['total_amount', 'paid', 'status', 'payment_method', 'payment_confirmed_at'])
        OrderStatusLog.objects.create(
            order=order,
            from_status=old_status,
            to_status=order.status,
            operator=request.user,
            reason='手动确认支付，等待陪玩开打',
        )
        message = '支付确认成功，等待陪玩开打'
    return Response({'message': message, 'order_no': order_no, 'status': order.status})


@api_view(['POST'])
@permission_classes([AllowAny])
def pause(request, order_no):
    order = Order.objects.filter(order_no=order_no).first()
    if not order:
        return Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    pause_order(order)
    return Response({'message': '计时已暂停'})


@api_view(['POST'])
@permission_classes([AllowAny])
def resume(request, order_no):
    order = Order.objects.filter(order_no=order_no).first()
    if not order:
        return Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    order = resume_order(order)
    return Response({'message': '计时已继续', 'paused_duration': order.paused_duration})


# ─── 购物车 ─────────────────────────────

@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def cart(request):
    if request.method == 'GET':
        qs = CartItem.objects.filter(user=request.user).select_related(
            'package__group', 'spec',
        ).order_by('-updated_at')
        return Response(CartItemSerializer(qs, many=True).data)

    serializer = CartItemCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    data = serializer.validated_data
    package = Package.objects.filter(id=data['package_id'], is_active=True).first()
    if not package:
        return Response({'detail': '商品不存在或已下架'}, status=status.HTTP_404_NOT_FOUND)
    if package.selling_mode == Package.SELLING_MODE_PLAYER_DESIGNATED:
        return Response({'detail': '陪玩师专属商品请直接下单，不支持加入购物车'}, status=status.HTTP_400_BAD_REQUEST)

    spec = None
    spec_id = data.get('spec_id')
    if spec_id:
        spec = PackageSpec.objects.filter(id=spec_id, package=package, is_active=True).first()
        if not spec:
            return Response({'detail': '规格不存在或不属于该商品'}, status=status.HTTP_404_NOT_FOUND)

    actual_price = spec.price if spec else package.base_price
    spec_id_snapshot = str(spec.id) if spec else ''
    spec_name = data.get('spec_name') or (spec.name if spec else '')
    spec_display_name = data.get('spec_display_name') or ''

    existing = CartItem.objects.filter(
        user=request.user,
        package=package,
        spec_id_snapshot=spec_id_snapshot,
    ).first()

    if existing:
        existing.quantity += data.get('quantity', 1)
        existing.price = actual_price
        existing.save(update_fields=['quantity', 'price', 'updated_at'])
        item = existing
    else:
        item = CartItem.objects.create(
            user=request.user,
            package=package,
            spec=spec,
            spec_id_snapshot=spec_id_snapshot,
            spec_name=spec_name,
            spec_display_name=spec_display_name,
            price=actual_price,
            quantity=data.get('quantity', 1),
            image_url=data.get('image_url') or package.cover_url,
            description=data.get('description') or package.description,
        )

    return Response(CartItemSerializer(item).data, status=status.HTTP_201_CREATED)


@api_view(['PUT', 'DELETE'])
@permission_classes([IsAuthenticated])
def cart_item(request, item_id):
    item = CartItem.objects.filter(id=item_id, user=request.user).first()
    if not item:
        return Response({'detail': '购物车项不存在'}, status=status.HTTP_404_NOT_FOUND)

    if request.method == 'DELETE':
        item.delete()
        return Response({'message': '已删除'})

    serializer = CartItemQuantitySerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    item.quantity = serializer.validated_data['quantity']
    item.save(update_fields=['quantity', 'updated_at'])
    return Response(CartItemSerializer(item).data)


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def clear_cart(request):
    CartItem.objects.filter(user=request.user).delete()
    return Response({'message': '购物车已清空'})
