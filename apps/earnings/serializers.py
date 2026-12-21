from decimal import Decimal, InvalidOperation

from rest_framework import serializers

from .models import PlayerEarning, Withdrawal


class PlayerEarningSerializer(serializers.ModelSerializer):
    order_no = serializers.CharField(source='order.order_no', read_only=True)
    surcharge_no = serializers.CharField(source='surcharge.surcharge_no', read_only=True, default=None)
    boss_name = serializers.SerializerMethodField()
    package_name = serializers.SerializerMethodField()
    spec_name = serializers.SerializerMethodField()
    commission_rate_source = serializers.SerializerMethodField()
    commission_rate_source_label = serializers.SerializerMethodField()
    status_text = serializers.SerializerMethodField()

    class Meta:
        model = PlayerEarning
        fields = [
            'id', 'order_no', 'source', 'surcharge_no', 'boss_name', 'package_name', 'spec_name',
            'commission_rate_source', 'commission_rate_source_label', 'gross_amount', 'commission_rate',
            'commission_amount', 'net_amount', 'reversed_amount', 'debt_offset_amount',
            'status', 'status_text', 'review_until',
            'available_at', 'available_amount', 'withdrawing_amount', 'withdrawn_amount',
            'freeze_reason', 'created_at',
        ]

    def get_boss_name(self, obj):
        profile = getattr(obj.order.boss_user, 'client_profile', None)
        nickname = (getattr(profile, 'nickname', '') or '').strip()
        return nickname or '未设置昵称'

    def get_package_name(self, obj):
        return obj.order.package_name_snapshot or getattr(obj.order.package, 'name', '') or '陪玩服务'

    def get_spec_name(self, obj):
        if obj.order.spec_name_snapshot:
            return obj.order.spec_name_snapshot
        # Never dereference mutable PackageSpec.name for historical display.
        names = dict.fromkeys(item.spec_name for item in obj.order.items.all() if item.spec_name)
        return ' / '.join(names)

    def get_commission_rate_source(self, obj):
        if obj.source == PlayerEarning.SOURCE_SURCHARGE:
            return 'surcharge'
        from .models import WalletLedger
        from .wallet import qmoney
        cache = getattr(self, '_rate_sources', None)
        if cache is None:
            self._rate_sources = cache = {}
        if obj.pk in cache:
            return cache[obj.pk]
        source = 'settled'
        consistent = (obj.commission_amount == qmoney(obj.gross_amount * obj.commission_rate / 100)
            and obj.net_amount == qmoney(obj.gross_amount - obj.commission_amount))
        override = getattr(obj.order, 'commission_override', None)
        if consistent and override is not None and obj.commission_rate == override.commission_rate:
            # A mutable override alone is not proof that an older wage was
            # synchronized. Require creation-time evidence or the real audited
            # recalculation ledger for this wage and this override version.
            audited = bool(override.created_by_id and override.reason and (
                override.updated_at <= obj.created_at or WalletLedger.objects.filter(
                    entry_type=WalletLedger.TYPE_EARNING_ADJUSTED, reference_type='earning',
                    reference_id=obj.pk, operator__isnull=False,
                    created_at__gte=override.updated_at, created_at__lte=obj.updated_at,
                    note=f'订单 {obj.order.order_no} 抽成调整为 {qmoney(obj.commission_rate)}%').exists()))
            if audited:
                source = 'order_adjustment'
        purchase_consistent = True
        if obj.order.commission_sources_snapshot:
            try:
                rates = {Decimal(str(row['rate'])) for row in obj.order.commission_sources_snapshot}
                purchase_consistent = rates == {obj.commission_rate}
            except (InvalidOperation, KeyError, TypeError, ValueError):
                purchase_consistent = False
        if source == 'settled' and consistent and purchase_consistent and (
                obj.order.commission_policy == 'product-spec-v1'
                and obj.order.commission_rate_snapshot is not None
                and obj.commission_rate == obj.order.commission_rate_snapshot):
            source = 'purchase_snapshot'
        cache[obj.pk] = source
        return source

    def get_commission_rate_source_label(self, obj):
        return {'purchase_snapshot': '下单时费率', 'order_adjustment': '订单调整费率',
            'settled': '本单结算费率', 'surcharge': '加价结算费率'}[self.get_commission_rate_source(obj)]

    def get_status_text(self, obj):
        if obj.status == PlayerEarning.STATUS_PENDING:
            return '审核中'
        if obj.status == PlayerEarning.STATUS_FROZEN:
            return '已冻结'
        if obj.status == PlayerEarning.STATUS_REVERSED:
            return '已冲销'
        if obj.withdrawing_amount > 0:
            return '提现中'
        withdrawable_total = max(
            Decimal('0.00'),
            obj.net_amount - obj.reversed_amount - obj.debt_offset_amount,
        )
        if obj.withdrawn_amount >= withdrawable_total and withdrawable_total > 0:
            return '已提现'
        if obj.withdrawn_amount > 0:
            return '部分已提现'
        if obj.debt_offset_amount > 0 and obj.available_amount <= 0:
            return '已抵扣'
        return '已审核'


class WithdrawalCreateSerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal('0.01'),
    )
    payment_method = serializers.ChoiceField(choices=Withdrawal.METHOD_CHOICES)
    account_name = serializers.CharField(max_length=80, trim_whitespace=True, required=False, allow_blank=True)
    account_no = serializers.CharField(max_length=150, trim_whitespace=True, required=False, allow_blank=True)
    request_id = serializers.JSONField(required=False, allow_null=True)
    request_note = serializers.CharField(required=False, allow_blank=True, max_length=300)

    def validate(self, attrs):
        if attrs['payment_method'] == Withdrawal.METHOD_DIAMONDS:
            forbidden = {'target_profile_id', 'actor_user_id', 'player_id', 'user_id', 'profile_id'} & set(self.initial_data)
            if forbidden:
                raise serializers.ValidationError({'detail': '钻石兑换仅允许本人钱包，不可指定收款账号'})
            from .diamond_withdrawals import validate_request_id, validate_diamond_amount
            attrs['request_id'] = validate_request_id(attrs.get('request_id'))
            attrs['amount'] = validate_diamond_amount(attrs['amount'])
        else:
            for name in ('account_name', 'account_no'):
                if not attrs.get(name):
                    raise serializers.ValidationError({name: '该字段是必填项。'})
            attrs.pop('request_id', None)
        return attrs


class WithdrawalSerializer(serializers.ModelSerializer):
    status_text = serializers.CharField(source='get_status_display', read_only=True)
    payment_method_text = serializers.CharField(source='get_payment_method_display', read_only=True)
    account_no_masked = serializers.SerializerMethodField()
    request_id = serializers.UUIDField(source='diamond_receipt.request_id', read_only=True, default=None)
    diamond_amount = serializers.IntegerField(source='diamond_receipt.diamond_amount', read_only=True, default=None)
    diamond_balance_after = serializers.DecimalField(source='diamond_receipt.diamond_balance_after', max_digits=12,
        decimal_places=1, coerce_to_string=False, read_only=True, default=None)
    target_profile_id = serializers.IntegerField(source='diamond_receipt.target_profile_id', read_only=True, default=None)
    actor_user_id = serializers.IntegerField(source='diamond_receipt.actor_id', read_only=True, default=None)

    class Meta:
        model = Withdrawal
        fields = [
            'withdrawal_no', 'amount', 'status', 'status_text', 'payment_method',
            'payment_method_text', 'account_name', 'account_no_masked', 'request_note',
            'reject_reason', 'admin_note', 'transfer_no', 'proof_url', 'reviewed_at',
            'paid_at', 'created_at', 'request_id', 'diamond_amount', 'diamond_balance_after',
            'target_profile_id', 'actor_user_id',
        ]

    def get_account_no_masked(self, obj):
        value = (obj.account_no or '').strip()
        if len(value) <= 4:
            return value
        return f"{'*' * min(8, len(value) - 4)}{value[-4:]}"


class WithdrawalAccountSerializer(serializers.Serializer):
    payment_method = serializers.ChoiceField(choices=[
        choice for choice in Withdrawal.METHOD_CHOICES if choice[0] != Withdrawal.METHOD_DIAMONDS
    ])
    account_name = serializers.CharField(max_length=80, trim_whitespace=True)
    account_no = serializers.CharField(max_length=150, trim_whitespace=True)
