from django.core.management.base import BaseCommand
from rest_framework.exceptions import ValidationError
from apps.orders.completion import complete_entire_order
from apps.orders.models import Order


class Command(BaseCommand):
    help = '按服务计时自动正常完成符合条件的订单（可由定时任务调用）'

    def handle(self, *args, **options):
        count = 0
        numbers = Order.objects.filter(order_type=Order.ORDER_TYPE_NORMAL,
            status=Order.STATUS_IN_PROGRESS, auto_completion_eligible=True,
            is_paused=False).values_list('order_no', flat=True).iterator()
        for number in numbers:
            try:
                order = complete_entire_order(number, due_only=True)
            except ValidationError as exc:
                self.stderr.write(f'{number}: {exc.detail}')
                continue
            if order.status == Order.STATUS_COMPLETED:
                count += 1
        self.stdout.write(f'自动完单 {count} 单')
