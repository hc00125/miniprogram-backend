"""Read-only, explicitly typed boss filters. Never invoke profile serializers."""
import re
from django.contrib.auth import get_user_model
from django.db.models import F, Q
from django.db.models.functions import Right, Upper
from rest_framework.exceptions import APIException, ValidationError
from apps.accounts.models import ClientProfile


class AmbiguousBossID(APIException):
    status_code = 409
    default_detail = '小程序展示ID不唯一，请改用老板档案编号或昵称核对；未自动选择账号'


def boss_identity(order):
    customer = order.customer if order.customer_id else None
    conflict = bool(order.boss_user_id and customer and customer.user_id
                    and order.boss_user_id != customer.user_id)
    user = None if conflict else (order.boss_user if order.boss_user_id else
                                  customer.user if customer and customer.user_id else None)
    profile = getattr(user, 'client_profile', None)
    display_id = profile.openid[-8:] if profile else ''
    display_id = display_id.upper() if re.fullmatch(r'[A-Za-z0-9_-]{8}', display_id) else None
    return {
        'boss_profile_id': str(profile.pk) if profile else None,
        'boss_display_id': display_id,
        'boss_nickname': profile.nickname if profile else '',
        'customer_number': str(customer.pk) if customer else None,
        'identity_conflict': conflict,
    }


def owned_by(users):
    # Never claim an order through a name: only explicit User relations count.
    return Q(boss_user_id__in=users) | Q(boss_user_id__isnull=True, customer__user_id__in=users)


def filter_orders(qs, params):
    mode = params.get('search_mode', 'q')
    if mode not in ('q', 'nickname', 'profile_id', 'boss_id') or any(
        len(params.getlist(key)) > 1 for key in ('search_mode', 'boss_profile_id', 'boss_id')
    ):
        raise ValidationError({'detail': '查询模式或编号参数不正确'})
    key = {'profile_id': 'boss_profile_id', 'boss_id': 'boss_id'}.get(mode)
    if any(name in params and name != key for name in ('boss_profile_id', 'boss_id')):
        raise ValidationError({'detail': '请使用对应的编号查询模式，不能混用编号'})
    if mode != 'q':
        # An inconsistent explicit owner/binding is not evidence for either boss.
        qs = qs.filter(Q(boss_user_id__isnull=True) | Q(customer__user_id__isnull=True)
                       | Q(boss_user_id=F('customer__user_id')))
    if key:
        value = params.get(key, '')
        if params.get('q', ''):
            raise ValidationError({'detail': '编号模式不能同时使用昵称或订单号'})
        if mode == 'profile_id':
            if not re.fullmatch(r'[1-9][0-9]{0,18}', value) or int(value) > 9223372036854775807:
                raise ValidationError({'detail': '老板档案编号须为有效正整数，不能含空格或前导零'})
            users = ClientProfile.objects.filter(pk=int(value)).values_list('user_id', flat=True)
            return qs.filter(owned_by(users))
        if not re.fullmatch(r'[A-Z0-9_-]{8}', value):
            raise ValidationError({'detail': '小程序展示ID须为原样8位大写字母、数字、下划线或短横线'})
        users = list(ClientProfile.objects.annotate(display_id=Upper(Right('openid', 8)))
                     .filter(display_id=value).values_list('user_id', flat=True)[:2])
        if len(users) > 1:
            raise AmbiguousBossID()
        return qs.filter(owned_by(users))
    if mode == 'nickname':
        text = params.get('q', '').strip()
        if len(params.getlist('q')) != 1 or not text or len(text) > 100:
            raise ValidationError({'detail': '请输入1至100字老板昵称或称呼'})
        users = get_user_model().objects.filter(Q(client_profile__nickname__icontains=text)
                 | Q(dispatch_customer__nickname__icontains=text)).values_list('pk', flat=True)
        # Unbound offline names match only their own orders; no automatic merge.
        return qs.filter(owned_by(users) | Q(customer__nickname__icontains=text))
    text = params.get('q', '').strip()[:100]
    if text:
        qs = qs.filter(Q(order_no__icontains=text) | Q(customer__nickname__icontains=text)
                       | Q(boss_user__client_profile__nickname__icontains=text))
    return qs
