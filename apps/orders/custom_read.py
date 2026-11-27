"""Allowlisted role projection; never serialize the purchase/audit JSON."""
from decimal import Decimal
from django.conf import settings
from apps.common.money import money

def order_fields(order,player=None):
    snap=order.staff_custom_snapshot
    if not snap:
        return {'content_mode':'catalog'}
    result={
        'content_mode':'custom','service_name':snap['service_name'],'service_content':snap['service_content'],
        'package_name':snap['service_name'],'billing_unit':snap['billing_unit'],
        'unit_price_yuan':snap['unit_price_yuan'],'purchased_hours':snap['hours'],
        'purchased_amount_yuan':snap['total_amount_yuan'],'source':order.source,
        'payment_method':order.payment_method,'paid':order.paid,'required_players':order.required_players,
        'target_players':[{'id':d.player_id,'name':d.player.name,'status':d.status} for d in order.designations.select_related('player').order_by('id')],
    }
    if player is not None:
        from apps.earnings.settlements import get_order_paid_revenue,split_money
        members=list(order.order_players.order_by('id').values_list('player_id',flat=True))
        allowed=player.pk in members or order.designations.filter(player=player).exists()
        if not allowed and order.fulfillment_mode=='public':
            from .services import can_player_grab_order_readonly
            allowed=can_player_grab_order_readonly(order,player)
        if allowed:
            index=members.index(player.pk) if player.pk in members else len(members)
            gross=split_money(money(get_order_paid_revenue(order)*Decimal(str(settings.FISH_CRACKER_EXCHANGE_RATE))),order.required_players)[min(index,order.required_players-1)]
            fee=money(gross*Decimal(snap['commission_rate'])/100)
            result['estimated_income_fish']=format(gross-fee,'.2f')
    return result

class CustomOrderReadMixin:
    custom_player_reader=False
    def to_representation(self,instance):
        data=super().to_representation(instance)
        data.update(order_fields(instance,self.context.get('player') if self.custom_player_reader else None))
        return data
