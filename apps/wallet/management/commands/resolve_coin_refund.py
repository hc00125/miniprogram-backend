"""Default to preview; applying only records already-authorized manual spending."""
import json
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from rest_framework.exceptions import APIException
from apps.wallet.coin_refund_resolution import resolve_coin_refund_manually


class Command(BaseCommand):
    help = '关联已核实的既有人工扣款以结清历史coin退款；默认预览，不扣钻、不退钻'

    def add_arguments(self, parser):
        parser.add_argument('--refund-no', required=True)
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--ledger', action='append', required=True, metavar='ID:YUAN',
                            help='既有人工扣款流水ID:本次分配人民币等值，可重复提供')
        parser.add_argument('--reason', required=True)
        parser.add_argument('--apply', action='store_true', default=False)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id']).first()
        if actor is None:
            raise CommandError('操作者不存在')
        allocations = []
        for token in options['ledger']:
            parts = token.split(':', 1)
            if len(parts) != 2:
                raise CommandError('--ledger格式为流水ID:分配金额（人民币等值）')
            allocations.append({'ledger_id': parts[0], 'amount_yuan': parts[1]})
        try:
            result = resolve_coin_refund_manually(
                refund_no=options['refund_no'], actor=actor, allocations=allocations,
                reason=options['reason'], apply=options['apply'])
        except APIException as exc:
            raise CommandError(str(exc.detail)) from None
        self.stdout.write(json.dumps(result, ensure_ascii=False))
