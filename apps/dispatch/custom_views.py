from django.http import JsonResponse
from apps.staff_console.business_views import dispatch_endpoint
from apps.staff_console.http import body, ConsoleError
from apps.staff_console.audit import strict_uuid
from apps.staff_console.models import Operation
from apps.orders.listing_eligibility import reservation_retry
from . import custom

@dispatch_endpoint(['GET'])
def options(request):
    from .custom_options import options as read_options
    return JsonResponse(read_options())

@dispatch_endpoint(['GET'])
def players(request):
    from .custom_options import players as read_players
    return JsonResponse(read_players(request.GET))

@dispatch_endpoint(['POST'])
def quote(request):
    return JsonResponse(custom.quote(body(request),request.user))

@dispatch_endpoint(['POST'])
def orders(request):
    from apps.staff_console.renewal_views import renewal_transaction
    with renewal_transaction():
        dto,replayed=custom.create(body(request),request.user)
    return JsonResponse(dto,status=200 if replayed else 201)

@dispatch_endpoint(['GET'])
def submission(request,key):
    key=str(strict_uuid(key))
    operation=Operation.objects.filter(pk=key,actor=request.user,action='dispatch.create_custom',status='succeeded').first()
    if not operation: raise ConsoleError('not_found','未查到成功回执；不代表原请求确定未执行',404)
    return JsonResponse(operation.result)
