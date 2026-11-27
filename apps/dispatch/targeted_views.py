from django.http import JsonResponse
from rest_framework import serializers
from apps.staff_console.business_views import dispatch_endpoint
from apps.staff_console.http import body, ConsoleError
from apps.staff_console.audit import execute_operation, strict_uuid
from .serializers import StrictInput, QuoteInput
from . import targeted
from django.core.paginator import Paginator
from apps.players.models import Player, PlayerServiceListing
from apps.orders.listing_eligibility import validate_listing, reservation_retry
from rest_framework.exceptions import APIException

@dispatch_endpoint(['GET'])
def players(request):
    qs=Player.objects.filter(status=Player.STATUS_APPROVED).order_by('pk')
    q=request.GET.get('q','').strip()[:100]
    if q:qs=qs.filter(name__icontains=q)
    page=Paginator(qs,25).get_page(request.GET.get('page','1'))
    return JsonResponse({'results':[{'id':p.pk,'name':p.name} for p in page],
        'page':page.number,'pages':page.paginator.num_pages,'count':page.paginator.count})

@dispatch_endpoint(['GET'])
def listings(request):
    raw=request.GET.get('player_id','')
    if not raw.isascii() or not raw.isdigit() or len(raw)>18:
        raise ConsoleError('invalid_request','请选择陪玩',400)
    rows=PlayerServiceListing.objects.filter(player_id=int(raw)).select_related('player__user__client_profile','player__player_type','player__minimum_designated_player_type','spec__package','spec__required_player_type').order_by('pk')
    result=[]
    for row in rows:
        reason=''
        try:
            validate_listing(row)
            if row.spec.package.product_type!='normal':reason='本入口仅支持普通单人服务'
        except APIException as exc:reason=str(exc.detail.get('detail','当前不可预约'))
        result.append({'id':row.pk,'player_id':row.player_id,'package_name':row.spec.package.name,'spec_name':row.spec.name,
            'unit_price_yuan':str(targeted.money(row.spec.price)),'available':not bool(reason),'unavailable_reason':reason,'max_hours':24})
    return JsonResponse({'results':result})

class TargetedQuoteInput(StrictInput):
    customer_ref=QuoteInput().fields['customer_ref']
    listing_id=serializers.IntegerField(min_value=1,max_value=9223372036854775807)
    hours=serializers.IntegerField(min_value=1,max_value=24)
    game_id=serializers.CharField(max_length=100,required=False,allow_blank=True,default='')
    boss_note=serializers.CharField(max_length=500,required=False,allow_blank=True,default='')

class TargetedCreateInput(TargetedQuoteInput):
    quote_version=serializers.CharField(max_length=5000)
    received=serializers.BooleanField()
    receipt_note=serializers.CharField(max_length=200)
    request_key=serializers.UUIDField()
    def validate_received(self,value):
        if value is not True:raise serializers.ValidationError('请确认已线下收款')
        return value

def parsed(request,cls):
    serializer=cls(data=body(request));serializer.is_valid(raise_exception=True)
    return serializer.validated_data

@dispatch_endpoint(['POST'])
def quote(request):
    return JsonResponse(targeted.quote(parsed(request,TargetedQuoteInput),request.user))

@dispatch_endpoint(['POST'])
def create(request):
    raw=body(request);key=strict_uuid(raw.get('request_key'))
    if strict_uuid(raw.pop('operation_id',str(key)))!=key:
        raise ConsoleError('operation_conflict','必须使用原提交号',409)
    if raw.get('received') is not True:
        raise ConsoleError('invalid_request','请明确确认已线下收款',400)
    serializer=TargetedCreateInput(data=raw);serializer.is_valid(raise_exception=True);data=serializer.validated_data
    def callback(operation):
        order=targeted.create(data,request.user)
        result={'order_no':order.order_no,'status':order.status,'operation_id':str(operation.pk),'actor_id':request.user.pk}
        return {'before':{},'after':dict(result,snapshot=order.targeted_dispatch.snapshot,receipt_id=order.dispatch_receipt.pk),
                'result':{'body':result,'operation_id':str(operation.pk)}}
    with reservation_retry():
        operation,replayed=execute_operation(actor=request.user,operation_id=key,action='dispatch.create_targeted',
            target_type='dispatch_submission',target_id=str(key),payload=data,reason=data['receipt_note'],callback=callback)
    return JsonResponse(operation.result['body'],status=200 if replayed else 201)


class CancelInput(StrictInput):
    operation_id=serializers.CharField()
    reason=serializers.CharField(max_length=200)


class CompleteInput(StrictInput):
    operation_id=serializers.CharField()
    confirmed=serializers.BooleanField()
    note=serializers.CharField(max_length=300)


def mutate_order(request,order_no,complete=False):
    from apps.orders.models import Order
    from .targeted_refunds import cancel_offline_targeted, complete_refund
    from .views import order_data, order_query
    raw=body(request)
    if complete and raw.get('confirmed') is not True:
        raise ConsoleError('invalid_request','请明确确认已人工全额退款',400)
    serializer=(CompleteInput if complete else CancelInput)(data=raw)
    serializer.is_valid(raise_exception=True);data=serializer.validated_data
    def callback(operation):
        order=order_query().select_for_update(of=('self',)).filter(order_no=order_no).first()
        if not order:raise ConsoleError('not_found','订单不存在',404)
        before=order_data(order,detail=True)
        if complete:complete_refund(order_no,request.user,operation,data['note'])
        else:cancel_offline_targeted(order,data['reason'],request.user)
        after=order_data(order_query().get(pk=order.pk),detail=True)
        return {'before':before,'after':after,'result':{'body':after,'operation_id':str(operation.pk)}}
    operation,_=execute_operation(actor=request.user,operation_id=data['operation_id'],
        action='dispatch.complete_offline_refund' if complete else 'dispatch.cancel_targeted',
        target_type='order',target_id=order_no,payload=data,reason=data['note'] if complete else data['reason'],
        order_no=order_no,callback=callback)
    return JsonResponse(operation.result['body'])


@dispatch_endpoint(['POST'])
def cancel(request,order_no):
    return mutate_order(request,order_no)


@dispatch_endpoint(['POST'])
def complete(request,order_no):
    return mutate_order(request,order_no,complete=True)
