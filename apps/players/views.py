import uuid

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.storage import default_storage
from django.db.models import Avg, Case, Count, Exists, ExpressionWrapper, F, FloatField, OuterRef, Value, When
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.accounts.models import ClientProfile
from apps.catalog.models import PlayerType
from apps.common.permissions import IsPlayerHistory, IsApprovedPlayer, current_player
from apps.common.tokens import generate_session_token
from apps.orders.models import Order, Rating
from apps.orders.serializers import AvailableOrderSerializer, OrderActionSerializer, OrderKookRoomSerializer, PlayerOrderDetailSerializer, PlayerOrderListSerializer
from apps.orders.services import can_player_grab_order, complete_order as complete_order_service, grab_order as grab_order_service, pause_order, resume_order, start_timer
from .models import Player, PlayerApplication, PlayerOrderNoticeSubscription
from .serializers import PlayerApplicationCreateSerializer, PlayerApplicationSerializer, PlayerLoginSerializer, PlayerSerializer


RATING_RESULT_LIMIT = 10


def django_operator(user):
    return user if isinstance(user, User) else None


def build_absolute_media_url(request, path):
    media_url = default_storage.url(path)
    if not media_url.startswith(('http://', 'https://', '/')):
        media_url = f'/{media_url}'
    return request.build_absolute_uri(media_url)


def build_player_ratings_payload(player, limit=RATING_RESULT_LIMIT):
    ratings = Rating.objects.filter(player=player).select_related('order__package').order_by('-created_at')
    summary = ratings.aggregate(
        average_rating=Avg('rating'),
        rating_count=Count('id'),
    )
    results = []
    for rating in ratings[:limit]:
        order = rating.order
        package_name = (
            order.package_name_snapshot
            or getattr(order.package, 'name', '')
            or '陪玩服务'
        )
        results.append({
            'id': rating.id,
            'rating': rating.rating,
            'comment': rating.comment or '',
            'package_name': package_name,
            'created_at': rating.created_at.isoformat(),
        })
    return {
        'player_id': player.id,
        'player_name': player.name,
        'summary': {
            'average_rating': round(float(summary['average_rating'] or 0), 1),
            'rating_count': summary['rating_count'] or 0,
            'total_orders': player.total_orders or 0,
        },
        'results': results,
    }


@api_view(['POST'])
@permission_classes([AllowAny])
def login(request):
    serializer = PlayerLoginSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    player_type = PlayerType.objects.filter(id=serializer.validated_data['type_id']).first()
    if not player_type:
        return Response({'detail': '打手类型不存在'}, status=status.HTTP_400_BAD_REQUEST)
    player, created = Player.objects.get_or_create(
        name=serializer.validated_data['name'],
        defaults={'player_type': player_type, 'status': Player.STATUS_APPROVED},
    )
    if created is False and not player.player_type_id:
        player.player_type = player_type
    token = generate_session_token()
    player.refresh_legacy_token(token)
    player.save()
    return Response({
        'token': token,
        'player': PlayerSerializer(player).data,
        'expires_at': player.token_expires_at.isoformat(),
    })


@api_view(['POST'])
@permission_classes([IsPlayerHistory])
def logout(request):
    player = current_player(request.user)
    player.is_online = False
    player.session_token = None
    player.save(update_fields=['is_online', 'session_token'])
    return Response({'message': '已退出登录'})


@api_view(['POST'])
@permission_classes([IsApprovedPlayer])
def update_online_status(request):
    """更新陪玩在线状态"""
    player = current_player(request.user)
    is_online = request.data.get('is_online')
    if not isinstance(is_online, bool):
        return Response({'detail': 'is_online 必须为布尔值 true/false'}, status=status.HTTP_400_BAD_REQUEST)
    player.is_online = is_online
    player.save(update_fields=['is_online', 'updated_at'])
    return Response({
        'id': player.id,
        'name': player.name,
        'is_online': player.is_online,
        'status': '在线' if player.is_online else '离线',
    })


@api_view(['GET'])
@permission_classes([IsPlayerHistory])
def me(request):
    return Response(PlayerSerializer(current_player(request.user)).data)


@api_view(['GET'])
@permission_classes([IsApprovedPlayer])
def order_notice_config(request):
    template_id = (settings.WECHAT_PLAYER_ORDER_TEMPLATE_ID or '').strip()
    player = current_player(request.user)
    subscription = PlayerOrderNoticeSubscription.objects.filter(
        player=player,
        template_id=template_id,
    ).first() if template_id else None
    return Response({
        'enabled': bool(template_id),
        'template_id': template_id,
        'page': settings.WECHAT_PLAYER_ORDER_TEMPLATE_PAGE,
        'available_count': subscription.available_count if subscription else 0,
    })


@api_view(['POST'])
@permission_classes([IsApprovedPlayer])
def confirm_order_notice_subscription(request):
    template_id = str(request.data.get('template_id') or '').strip()
    accepted = request.data.get('accepted') is True
    configured_template = (settings.WECHAT_PLAYER_ORDER_TEMPLATE_ID or '').strip()
    if not configured_template or template_id != configured_template:
        return Response({'detail': '接单订阅消息模板未配置或已更新'}, status=status.HTTP_400_BAD_REQUEST)
    if not accepted:
        return Response({
            'message': '未授权接单订阅消息',
            'enabled': True,
            'template_id': configured_template,
            'page': settings.WECHAT_PLAYER_ORDER_TEMPLATE_PAGE,
            'available_count': 0,
        })

    player = current_player(request.user)
    subscription, _ = PlayerOrderNoticeSubscription.objects.get_or_create(
        player=player,
        defaults={'template_id': configured_template},
    )
    if subscription.template_id != configured_template:
        subscription.template_id = configured_template
        subscription.available_count = 0
    subscription.available_count += 1
    subscription.last_subscribed_at = timezone.now()
    subscription.save(update_fields=['template_id', 'available_count', 'last_subscribed_at', 'updated_at'])
    return Response({
        'message': '已开启下一次接单提醒',
        'enabled': True,
        'template_id': configured_template,
        'page': settings.WECHAT_PLAYER_ORDER_TEMPLATE_PAGE,
        'available_count': subscription.available_count,
    })


@api_view(['GET'])
@permission_classes([AllowAny])
def player_ratings(request, player_id):
    player = Player.objects.filter(id=player_id, status=Player.STATUS_APPROVED).first()
    if not player:
        return Response({'detail': '陪玩师不存在或已下架'}, status=status.HTTP_404_NOT_FOUND)
    return Response(build_player_ratings_payload(player))


@api_view(['GET'])
@permission_classes([IsPlayerHistory])
def my_ratings(request):
    return Response(build_player_ratings_payload(current_player(request.user)))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser])
def upload_application_audio(request):
    file_obj = request.FILES.get('file')
    if not file_obj:
        return Response({'detail': '缺少音频文件'}, status=status.HTTP_400_BAD_REQUEST)

    allowed_types = {
        'audio/mpeg': 'mp3',
        'audio/mp3': 'mp3',
        'audio/mp4': 'm4a',
        'audio/x-m4a': 'm4a',
        'audio/aac': 'aac',
        'audio/wav': 'wav',
        'audio/x-wav': 'wav',
    }
    extension = allowed_types.get(file_obj.content_type)
    if not extension:
        original_name = (getattr(file_obj, 'name', '') or '').lower()
        if original_name.endswith('.mp3'):
            extension = 'mp3'
        elif original_name.endswith('.m4a'):
            extension = 'm4a'
        elif original_name.endswith('.aac'):
            extension = 'aac'
        elif original_name.endswith('.wav'):
            extension = 'wav'
    if not extension:
        return Response({'detail': '只支持 MP3/M4A/AAC/WAV 音频'}, status=status.HTTP_400_BAD_REQUEST)

    if file_obj.size > 20 * 1024 * 1024:
        return Response({'detail': '音频文件不能超过 20MB'}, status=status.HTTP_400_BAD_REQUEST)

    path = default_storage.save(f'player-audio/{request.user.id}_{uuid.uuid4().hex}.{extension}', file_obj)
    audio_url = build_absolute_media_url(request, path)
    title = request.data.get('title') or getattr(file_obj, 'name', '') or '音频自我介绍'
    return Response({
        'audio_intro_url': audio_url,
        'audio_intro_title': title,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def apply(request):
    serializer = PlayerApplicationCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    latest = PlayerApplication.objects.filter(user=request.user).order_by('-submitted_at').first()
    if latest and latest.status == PlayerApplication.STATUS_PENDING:
        return Response({'detail': '陪玩师申请审核中'}, status=status.HTTP_400_BAD_REQUEST)
    application = serializer.save(user=request.user, status=PlayerApplication.STATUS_PENDING)
    profile = getattr(request.user, 'client_profile', None)
    if profile:
        profile.player_status = ClientProfile.PLAYER_STATUS_PENDING
        profile.save(update_fields=['player_status', 'updated_at'])
    return Response(PlayerApplicationSerializer(application).data, status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def apply_status(request):
    from apps.accounts.player_eligibility import effective_player
    application = PlayerApplication.objects.filter(user=request.user).order_by('-submitted_at').first()
    profile = getattr(request.user, 'client_profile', None)
    return Response({
        'player_status': effective_player(profile)['state'] if profile else 'none',
        'effective_player': effective_player(profile) if profile else {'state': 'none', 'eligible': False, 'removed': False, 'player_id': None, 'removal_operation_id': None},
        'player_removed': bool(profile and profile.player_removed),
        'historical_player': PlayerSerializer(getattr(request.user, 'player_profile', None)).data if profile and profile.player_removal_review_after and not effective_player(profile)['eligible'] and hasattr(request.user, 'player_profile') else None,
        'application': PlayerApplicationSerializer(application).data if application else None,
        'player': PlayerSerializer(getattr(request.user, 'player_profile', None)).data if profile and effective_player(profile)['eligible'] else None,
    })


@api_view(['GET'])
@permission_classes([IsApprovedPlayer])
def available_orders(request):
    player = current_player(request.user)
    orders = Order.objects.filter(status=Order.STATUS_WAITING).select_related('package', 'addon').prefetch_related('order_players')
    result = []
    for order in orders:
        order.can_player_grab = can_player_grab_order(order, player)
        if order.can_player_grab:
            result.append(order)
    return Response(AvailableOrderSerializer(result, many=True, context={'player': player}).data)


@api_view(['POST'])
@permission_classes([IsApprovedPlayer])
def grab(request):
    serializer = OrderActionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        order = grab_order_service(serializer.validated_data['order_no'], current_player(request.user), django_operator(request.user))
    except Order.DoesNotExist:
        return Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    return Response({'message': '接单成功', 'order_no': order.order_no, 'status': order.status})


@api_view(['GET'])
@permission_classes([IsPlayerHistory])
def my_orders(request):
    player = current_player(request.user)
    orders = Order.objects.filter(order_players__player=player).select_related('package', 'addon').order_by('-order_players__grab_time')
    return Response(PlayerOrderListSerializer(orders, many=True, context={'player': player}).data)


@api_view(['GET'])
@permission_classes([IsPlayerHistory])
def order_detail(request, order_no):
    player = current_player(request.user)
    order = Order.objects.filter(order_no=order_no).select_related('package', 'addon').prefetch_related('order_players__player__player_type').first()
    if not order:
        return Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    if not order.order_players.filter(player=player).exists():
        return Response({'detail': '您不是这个订单的打手'}, status=status.HTTP_403_FORBIDDEN)
    return Response(PlayerOrderDetailSerializer(order).data)


@api_view(['POST'])
@permission_classes([IsPlayerHistory])
def set_kook_room(request, order_no):
    player = current_player(request.user)
    order = Order.objects.filter(order_no=order_no).first()
    if not order:
        return Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    if not order.order_players.filter(player=player).exists():
        return Response({'detail': '您不是这个订单的打手'}, status=status.HTTP_403_FORBIDDEN)
    if order.status in {Order.STATUS_COMPLETED, Order.STATUS_CANCELLED}:
        return Response({'detail': '当前订单状态不能填写 KOOK 房间号'}, status=status.HTTP_400_BAD_REQUEST)

    serializer = OrderKookRoomSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    room_number = serializer.validated_data['kook_room_number']
    order.kook_room_number = room_number
    order.kook_room_updated_at = timezone.now()
    order.kook_room_updated_by = django_operator(request.user)
    order.save(update_fields=['kook_room_number', 'kook_room_updated_at', 'kook_room_updated_by'])
    return Response({
        'message': 'KOOK 房间号已保存',
        'order_no': order.order_no,
        'kook_room_number': order.kook_room_number,
        'kook_room_updated_at': order.kook_room_updated_at,
    })


@api_view(['POST'])
@permission_classes([IsPlayerHistory])
def start_timer_view(request):
    serializer = OrderActionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    order = Order.objects.filter(order_no=serializer.validated_data['order_no']).first()
    if not order:
        return Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    if not order.kook_room_number:
        return Response({'detail': '请先填写 KOOK 房间号'}, status=status.HTTP_400_BAD_REQUEST)
    order = start_timer(order, current_player(request.user))
    return Response({'message': '计时已开始', 'timer_started_at': order.timer_started_at.isoformat()})


@api_view(['POST'])
@permission_classes([IsPlayerHistory])
def complete(request):
    serializer = OrderActionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    order = Order.objects.filter(order_no=serializer.validated_data['order_no']).first()
    if not order:
        return Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    if not order.kook_room_number:
        return Response({'detail': '请先填写 KOOK 房间号'}, status=status.HTTP_400_BAD_REQUEST)
    order = complete_order_service(order, current_player(request.user), django_operator(request.user))
    return Response({'message': '已标记完成', 'order_no': order.order_no, 'status': order.status})


@api_view(['POST'])
@permission_classes([IsPlayerHistory])
def pause(request, order_no):
    player = current_player(request.user)
    order = Order.objects.filter(order_no=order_no).first()
    if not order:
        return Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    if not order.order_players.filter(player=player).exists():
        return Response({'detail': '您不是这个订单的打手'}, status=status.HTTP_403_FORBIDDEN)
    pause_order(order)
    return Response({'message': '计时已暂停'})


@api_view(['GET'])
@permission_classes([AllowAny])
def list(request):
    """获取陪玩师列表"""
    active_orders = Order.objects.filter(
        order_players__player=OuterRef('pk'),
        status=Order.STATUS_IN_PROGRESS,
    )
    queryset = Player.objects.filter(status=Player.STATUS_APPROVED).select_related(
        'player_type', 'user', 'user__client_profile',
    ).annotate(
        has_active_order=Exists(active_orders),
        avg_rating_value=Case(
            When(
                rating_count__gt=0,
                then=ExpressionWrapper(F('total_rating') * 1.0 / F('rating_count'), output_field=FloatField()),
            ),
            default=Value(0.0),
            output_field=FloatField(),
        ),
    )

    type_id = request.query_params.get('type_id')
    if type_id:
        queryset = queryset.filter(player_type_id=type_id)

    is_online = request.query_params.get('is_online')
    if is_online is not None:
        queryset = queryset.filter(is_online=is_online.lower() == 'true')

    search = request.query_params.get('search')
    if search:
        queryset = queryset.filter(name__icontains=search)

    ordering = request.query_params.get('ordering', '-avg_rating')
    ordering_map = {
        'avg_rating': 'avg_rating_value',
        '-avg_rating': '-avg_rating_value',
        'total_orders': 'total_orders',
        '-total_orders': '-total_orders',
        'created_at': 'created_at',
        '-created_at': '-created_at',
    }
    queryset = queryset.order_by(ordering_map.get(ordering, '-avg_rating_value'), 'id')

    result = []
    for player in queryset:
        avatar_url = None
        if hasattr(player, 'user') and player.user:
            profile = getattr(player.user, 'client_profile', None)
            if profile:
                avatar_url = profile.avatar_url
        result.append({
            'id': player.id,
            'name': player.name,
            'avatar_url': avatar_url,
            'bio': player.bio,
            'audio_intro_url': player.audio_intro_url,
            'audio_intro_title': player.audio_intro_title,
            'player_type': {
                'id': player.player_type.id,
                'name': player.player_type.name,
                'price_extra': player.player_type.price_extra or 0,
            } if player.player_type else None,
            'avg_rating': round(player.avg_rating, 1) if player.avg_rating else 0,
            'rating_count': player.rating_count or 0,
            'total_orders': player.total_orders or 0,
            'is_online': player.is_online,
            'status': '接单中' if player.has_active_order else ('在线' if player.is_online else '离线'),
            'created_at': player.created_at.isoformat() if player.created_at else None,
        })
    return Response(result)


@api_view(['POST'])
@permission_classes([IsPlayerHistory])
def resume(request, order_no):
    player = current_player(request.user)
    order = Order.objects.filter(order_no=order_no).first()
    if not order:
        return Response({'detail': '订单不存在'}, status=status.HTTP_404_NOT_FOUND)
    if not order.order_players.filter(player=player).exists():
        return Response({'detail': '您不是这个订单的打手'}, status=status.HTTP_403_FORBIDDEN)
    order = resume_order(order)
    return Response({'message': '计时已继续', 'paused_duration': order.paused_duration})
