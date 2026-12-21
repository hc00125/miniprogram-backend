"""Staff-custom-v1: validated purchase contracts on the formal Order graph.

Never accepts a wage, payment transaction, or catalogue price override.
The signed quote is stateless so recovery does not depend on a worker cache.
"""
import copy
import json
import re
from decimal import Decimal, ROUND_DOWN
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from apps.accounts.models import ClientProfile
from apps.accounts.access import account_restriction_payload
from apps.catalog.models import GameService, PackageGroup, Package, PackageSpec, PlayerType
from apps.common.money import money
from apps.orders.models import Order, OrderItem, OrderStatusLog
from apps.orders.kook_notifications import order_event_boundary
from apps.earnings.settlements import split_money
from apps.earnings.models import PlayerEarning, PlayerWallet, WalletLedger
from apps.staff_console.audit import execute_operation, strict_uuid
from apps.staff_console.http import ConsoleError
from .models import Customer, DispatchReceipt
from .services import digest

SCHEMA = 'staff-custom-v1'
FIELDS = frozenset(('customer_ref','game_service_id','group_id','product_type','service_name','service_content','fulfillment_mode','required_players','required_player_types','target_player_ids','requires_escort_qualification','billing_unit','hours','unit_price_yuan','commission_rate','game_id','template_package_id','template_spec_id'))
CREATE_FIELDS = FIELDS | {'quote_version','received','receipt_note','request_key','operation_id'}
INTERNAL = 'staff_custom_internal'

def invalid(message):
    raise ConsoleError('invalid_custom_dispatch',message,400)

def positive_id(value):
    if type(value) is not int or not 0 < value <= 9223372036854775807:
        invalid('配置或账号ID不正确')
    return value

def text(value,limit,label,optional=False):
    if not isinstance(value,str) or len(value)>limit or (not optional and not value.strip()):
        invalid(label+'不能为空或超过长度限制')
    return value

def decimal_input(value,label,allow_zero=False,upper=None):
    if not isinstance(value,str) or not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,2})?',value) or len(value)>24:
        invalid(label+'必须是最多两位小数的十进制字符串')
    amount=Decimal(value)
    if amount < 0 or (not allow_zero and amount == 0) or (upper is not None and amount>upper):
        invalid(label+'超出合法范围')
    return format(amount,'.2f')

def maximum_amount():
    def cap(model,field):
        f=model._meta.get_field(field)
        return Decimal(10)**(f.max_digits-f.decimal_places)-Decimal(10)**(-f.decimal_places)
    exchange=Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE))
    if not exchange.is_finite() or exchange<=0:
        raise ConsoleError('invalid_exchange_rate','鱼干换算配置不可用',503)
    financial=min(cap(PlayerEarning,'gross_amount'),cap(PlayerWallet,'pending_balance'),cap(WalletLedger,'delta'),cap(WalletLedger,'balance_after'))
    return min(cap(DispatchReceipt,'received_amount'),(financial/exchange).quantize(Decimal('.01'),rounding=ROUND_DOWN))

def customer_state(ref,actor,lock=False):
    if not isinstance(ref,str) or not re.fullmatch(r'(customer|user):[1-9][0-9]{0,17}',ref):
        invalid('请选择真实老板')
    kind,num=ref.split(':'); num=int(num)
    qs=Customer.objects
    if lock: qs=qs.select_for_update(no_key=True,nowait=True)
    customer=qs.filter(**({'pk':num} if kind=='customer' else {'user_id':num})).first()
    profile=None
    if kind=='customer' and not customer: invalid('客户不存在')
    uid=customer.user_id if customer else num
    if uid:
        user=get_user_model().objects.filter(pk=uid,is_active=True).first()
        if not user or account_restriction_payload(user): invalid('老板账号当前不可用')
        profile=ClientProfile.objects.filter(user_id=uid).first()
        if kind=='user' and not profile: invalid('小程序用户不存在')
    if lock and not customer:
        customer=Customer.objects.create(user_id=uid,nickname=profile.nickname or '用户'+str(uid),created_by=actor)
    return customer,{'ref':ref,'nickname':customer.nickname if customer else profile.nickname,'bound':bool(uid),'user_id':uid}

def normalize(raw):
    if not isinstance(raw,dict) or set(raw)!=FIELDS: invalid('定制报价字段不符合合同')
    data=copy.deepcopy(raw)
    for field in ('game_service_id','group_id'): positive_id(data[field])
    for field in ('template_package_id','template_spec_id'):
        if data[field] is not None: positive_id(data[field])
    for field,limit in (('service_name',80),('service_content',300),('game_id',100)):
        text(data[field],limit,field,optional=field=='game_id')
    if not isinstance(data['product_type'],str) or data['product_type'] not in dict(Package.PRODUCT_TYPE_CHOICES): invalid('服务类型不正确')
    unit='order' if data['product_type']=='guarantee' else 'hour'
    if data['billing_unit']!=unit: invalid('服务类型与计价单位不一致')
    if unit=='hour':
        if type(data['hours']) is not int or not 1<=data['hours']<=24: invalid('小时数须为1–24整小时')
    elif data['hours'] is not None: invalid('保底按单不填写小时数')
    if type(data['required_players']) is not int or data['required_players'] not in (1,2,3): invalid('本入口支持1–3人')
    if type(data['requires_escort_qualification']) is not bool: invalid('护航资格要求不正确')
    data['unit_price_yuan']=decimal_input(data['unit_price_yuan'],'整组单价')
    data['commission_rate']=decimal_input(data['commission_rate'],'抽成比例',True,Decimal(100))
    if data['fulfillment_mode']=='targeted':
        ids=data['target_player_ids']
        if not isinstance(ids,list) or len(ids)!=data['required_players'] or data['required_player_types']!=[]: invalid('指定人数必须等于完整名单，且不混排公开名额')
        for pk in ids: positive_id(pk)
        if len(set(ids))!=len(ids): invalid('指定名单不能重复')
        return data
    if data['fulfillment_mode']!='public': invalid('接单模式不正确')
    if data['target_player_ids']!=[]: invalid('公开单不能带指定名单')
    rows=data['required_player_types']
    if not isinstance(rows,list) or not rows or len(rows)>3: invalid('请选择真实档位名额')
    seen=set()
    for row in rows:
        if not isinstance(row,dict) or set(row)!={'type_id','count'}: invalid('档位名额格式不正确')
        positive_id(row['type_id'])
        if row['type_id'] in seen or type(row['count']) is not int or row['count'] not in (1,2,3): invalid('档位名额重复或人数不正确')
        seen.add(row['type_id'])
    if sum(r['count'] for r in rows)!=data['required_players']: invalid('档位人数必须等于接单人数')
    return data

def validate(raw,actor,lock=False):
    data=normalize(raw)
    query=lambda model:model.objects.select_for_update(no_key=True) if lock else model.objects
    game=query(GameService).filter(pk=data['game_service_id'],is_active=True).first()
    group=query(PackageGroup).filter(pk=data['group_id'],game_service=game,is_active=True).first()
    if not game or not group: invalid('游戏或服务分类已停用或归属不符')
    types=list(query(PlayerType).filter(pk__in=[r['type_id'] for r in data['required_player_types']],is_active=True).order_by('pk'))
    if len(types)!=len(data['required_player_types']): invalid('档位配置已变化')
    template=None;spec=None
    if data['template_spec_id'] and not data['template_package_id']: invalid('模板规格必须属于选中商品')
    if data['template_package_id']:
        template=query(Package).filter(pk=data['template_package_id'],group=group,product_type=data['product_type'],selling_mode='public',is_active=True,is_custom=False).first()
        if not template: invalid('模板商品不兼容或已停用')
        if data['template_spec_id']:
            spec=query(PackageSpec).filter(pk=data['template_spec_id'],package=template,is_active=True).first()
            if not spec: invalid('模板规格不兼容或已停用')
    players=[]
    if data['fulfillment_mode']=='targeted':
        from apps.players.models import Player
        from apps.orders.designations import validate_designated_players
        from apps.orders.listing_eligibility import locked_player
        if lock:
            players_by_id={pk:locked_player(pk) for pk in sorted(data['target_player_ids'])}
            if any(p.user_id not in getattr(actor,'_custom_user_ids',set()) for p in players_by_id.values()): invalid('陪玩账号绑定已变化，请重新核价')
        else:
            players_by_id={p.pk:p for p in Player.objects.select_related('user','player_type').filter(pk__in=data['target_player_ids'])}
        validate_designated_players(data['target_player_ids'],data['required_players'])
        players=[players_by_id[pk] for pk in data['target_player_ids']]
        for player in players:
            error=player_error(player,data['requires_escort_qualification'])
            if error: invalid(error)
    customer,cstate=customer_state(data['customer_ref'],actor,lock)
    if lock and cstate['user_id'] and cstate['user_id'] not in getattr(actor,'_custom_user_ids',set()): invalid('老板绑定已变化，请重新核价')
    total=money(Decimal(data['unit_price_yuan'])*(data['hours'] if data['billing_unit']=='hour' else 1))
    if total>maximum_amount(): invalid('总金额超出合法收款和鱼干工资字段容量')
    basis={'actor_id':actor.pk,'input':data,'customer':cstate,'game':[game.pk,game.name],'group':[group.pk,group.name],
        'types':[(t.pk,t.name,t.priority) for t in types], 'template':[template.pk,template.name,template.base_price,str(template.commission_rate)] if template else None,
        'spec':[spec.pk,spec.name,spec.price,str(spec.commission_rate)] if spec else None,'exchange':str(settings.FISH_CRACKER_EXCHANGE_RATE),'players':[(p.pk,p.name,p.user_id,p.player_type_id,p.player_type.priority) for p in players]}
    version=salted_hmac(SCHEMA,json.dumps(basis,sort_keys=True,ensure_ascii=False,separators=(',',':')),algorithm='sha256').hexdigest()
    slots=[]
    for index,gross in enumerate(split_money(money(total*Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE))),data['required_players'])):
        commission=money(gross*Decimal(data['commission_rate'])/100)
        slots.append({'slot_index':index+1,'player_id':players[index].pk if players else None,'player_name':players[index].name if players else '公开名额'+str(index+1),'gross_fish':format(gross,'.2f'),'commission_fish':format(commission,'.2f'),'net_fish':format(gross-commission,'.2f')})
    sums={key:sum((Decimal(s[key]) for s in slots),Decimal(0)) for key in ('gross_fish','commission_fish','net_fish')}
    preview={key:format(val,'.2f') for key,val in sums.items()}
    preview.update(platform_amount_yuan=format(money(sums['commission_fish']/Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE))),'.2f'),slots=slots,allocation_note='沿原结算成员ID顺序按分分摊，实际接受顺序确定分尾差；预览不发工资')
    q=dict(schema_version=SCHEMA,actor_id=actor.pk,quote_version=version,normalized_input=data,customer={k:v for k,v in cstate.items() if k!='user_id'},target_players=[{'id':p.pk,'name':p.name} for p in players],total_amount_yuan=format(total,'.2f'),settlement_preview=preview)
    q.update({key:data[key] for key in ('service_name','service_content','fulfillment_mode','billing_unit','hours','unit_price_yuan','required_players','commission_rate')})
    return q,customer

def player_error(player,escort=False):
    from apps.orders.listing_eligibility import eligibility_error
    reason=eligibility_error(player)
    if reason: return reason
    if not player.user_id or not player.player_type_id or not player.player_type.is_active: return '陪玩账号或档位不可用'
    if escort:
        from apps.players.escort_qualification import player_has_approved_escort_qualification
        if not player_has_approved_escort_qualification(player): return '陪玩当前没有有效护航资格'
    return ''

def quote(raw,actor):
    return validate(raw,actor)[0]

@transaction.atomic
@order_event_boundary
def create(raw,actor):
    if not isinstance(raw,dict) or set(raw)!=CREATE_FIELDS: invalid('创建字段不符合合同')
    key=str(strict_uuid(raw['request_key']))
    if str(strict_uuid(raw['operation_id']))!=key: raise ConsoleError('operation_conflict','操作号必须使用原提交号',409)
    if raw['received'] is not True: invalid('请明确核实收到本单金额')
    text(raw['receipt_note'],200,'收款说明');text(raw['quote_version'],128,'报价版本')
    def callback(operation):
        actor=operation.actor
        q,customer=validate({k:raw[k] for k in FIELDS},actor,lock=True)
        if q['quote_version']!=raw['quote_version']: raise ConsoleError('quote_changed','内容或配置已变化，请重新核价确认收款',409)
        data=q['normalized_input']
        package,_=Package.objects.get_or_create(selling_mode=INTERNAL,group_id=data['group_id'],product_type=data['product_type'],requires_escort_qualification=data['requires_escort_qualification'],defaults={'name':'客服定制内部载体','is_active':False,'base_price':0,'player_count':1})
        if package.is_active or package.owner_player_id: invalid('内部载体隔离状态不正确')
        snapshot=dict(data,schema_version=SCHEMA,total_amount_yuan=q['total_amount_yuan'],quote_version=raw['quote_version'],request_key=key,actor_id=actor.pk)
        types=PlayerType.objects.in_bulk([r['type_id'] for r in data['required_player_types']])
        snapshot['qualification_snapshot']=[dict(row,type_name=types[row['type_id']].name,minimum_priority=types[row['type_id']].priority,source='staff_custom') for row in data['required_player_types']]
        snapshot['target_players']=q['target_players']
        sources=([dict(package_id=package.pk,spec_id=None,rate=data['commission_rate'],player_id=pk,type_id=None) for pk in data['target_player_ids']] if data['fulfillment_mode']=='targeted' else [dict(package_id=package.pk,spec_id=None,rate=data['commission_rate'],player_id=None,type_id=row['type_id']) for row in data['required_player_types'] for _ in range(row['count'])])
        from apps.orders.services import generate_order_no
        order=Order.objects.create(order_no=generate_order_no(),source='staff',customer=customer,boss_user=customer.user,created_by=actor,boss_wechat='customer:'+str(customer.pk),package=package,package_name_snapshot=data['service_name'],boss_note=data['service_content'],game_id=data['game_id'],staff_custom_snapshot=snapshot,
            required_players=data['required_players'],designated_types=snapshot['qualification_snapshot'],designated_players=data['target_player_ids'] or None,fulfillment_mode=data['fulfillment_mode'],booked_hours=data['hours'] or 1,total_price_per_hour=float(data['unit_price_yuan']),total_amount=float(q['total_amount_yuan']),paid=True,payment_method='staff_offline',payment_confirmed_at=timezone.now(),payment_confirmed_by=actor,
            commission_policy='product-spec-v1',commission_rate_snapshot=Decimal(data['commission_rate']),commission_sources_snapshot=sources)
        OrderItem.objects.create(order=order,package=package,package_name=data['service_name'],description=data['service_content'],unit_price=float(data['unit_price_yuan']),quantity=data['hours'] or 1,amount=float(q['total_amount_yuan']))
        if data['fulfillment_mode']=='targeted':
            from apps.players.models import Player
            from apps.orders.models import OrderDesignation
            from apps.orders.designations import DESIGNATION_TTL_MINUTES
            from datetime import timedelta
            for pk in data['target_player_ids']:
                OrderDesignation.objects.create(order=order,player=Player.objects.get(pk=pk),expires_at=timezone.now()+timedelta(minutes=DESIGNATION_TTL_MINUTES))
        receipt=DispatchReceipt.objects.create(order=order,request_key=key,request_digest=digest(raw),received_amount=Decimal(q['total_amount_yuan']),receipt_note=raw['receipt_note'],created_by=actor)
        OrderStatusLog.objects.create(order=order,from_status=order.status,to_status=order.status,operator=actor,reason='客服核实线下收款后创建定制派单；未扣小程序钻石')
        dto=dict(schema_version=SCHEMA,request_key=key,operation_id=key,actor_id=actor.pk,action='dispatch.create_custom',status='succeeded',order_no=order.order_no,order_status=order.status,quote_version=raw['quote_version'],request_payload=copy.deepcopy(raw),total_amount_yuan=q['total_amount_yuan'],service_name=data['service_name'],source='staff',payment_method='staff_offline',paid=True)
        return {'before':{},'after':{'order_no':order.order_no,'receipt_id':receipt.pk,'purchase':snapshot,'settlement_preview':q['settlement_preview']},'result':dto}
    operation,replayed=execute_operation(actor=actor,operation_id=key,action='dispatch.create_custom',target_type='dispatch_custom_submission',target_id=key,payload=raw,reason=raw['receipt_note'],callback=callback)
    return operation.result,replayed
