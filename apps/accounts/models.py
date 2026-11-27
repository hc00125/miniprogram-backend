from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q


class VipTier(models.Model):
    code = models.CharField(max_length=30, unique=True, verbose_name='等级代码')
    name = models.CharField(max_length=50, verbose_name='等级名称')
    min_consumption = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='最低累计消费(元)',
    )
    benefits = models.JSONField(default=list, blank=True, verbose_name='会员权益')
    feature_codes = models.JSONField(default=list, blank=True, verbose_name='可执行权益代码')
    badge_color = models.CharField(max_length=20, default='green', verbose_name='徽章主题')
    sort_order = models.IntegerField(default=0, verbose_name='排序')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'vip_tiers'
        verbose_name = '老板VIP等级'
        verbose_name_plural = '老板VIP等级'
        ordering = ['min_consumption', 'sort_order', 'id']
        constraints = [
            models.CheckConstraint(
                check=Q(min_consumption__gte=Decimal('0.00')),
                name='vip_tier_min_consumption_non_negative',
            ),
        ]

    def __str__(self):
        return f'{self.name}（满¥{self.min_consumption}）'


class ClientProfile(models.Model):
    PLAYER_STATUS_NONE = 'none'
    PLAYER_STATUS_PENDING = 'pending'
    PLAYER_STATUS_APPROVED = 'approved'
    PLAYER_STATUS_REJECTED = 'rejected'

    PLAYER_STATUS_CHOICES = [
        (PLAYER_STATUS_NONE, '未申请'),
        (PLAYER_STATUS_PENDING, '审核中'),
        (PLAYER_STATUS_APPROVED, '已通过'),
        (PLAYER_STATUS_REJECTED, '已拒绝'),
    ]

    ACCOUNT_STATUS_ACTIVE = 'active'
    ACCOUNT_STATUS_SUSPENDED = 'suspended'
    ACCOUNT_STATUS_BANNED = 'banned'
    ACCOUNT_STATUS_CHOICES = [
        (ACCOUNT_STATUS_ACTIVE, '正常'),
        (ACCOUNT_STATUS_SUSPENDED, '暂停使用'),
        (ACCOUNT_STATUS_BANNED, '永久封禁'),
    ]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='client_profile')
    openid = models.CharField(max_length=128, unique=True)
    unionid = models.CharField(max_length=128, blank=True, default='')
    nickname = models.CharField(max_length=100, blank=True, default='', unique=True)
    nickname_customized = models.BooleanField('用户自定义昵称', default=False)
    avatar_url = models.URLField(blank=True, default='')
    role = models.CharField(max_length=20, default='client')
    player_status = models.CharField(max_length=20, choices=PLAYER_STATUS_CHOICES, default=PLAYER_STATUS_NONE)
    player_removed = models.BooleanField(default=False, db_index=True, verbose_name='已移除陪玩资格')
    player_removal_reason = models.CharField(max_length=2000, blank=True, default='')
    player_removal_operation_id = models.UUIDField(null=True, blank=True, editable=False)
    player_removal_review_after = models.DateTimeField(null=True, blank=True, editable=False)
    account_status = models.CharField(
        max_length=20,
        choices=ACCOUNT_STATUS_CHOICES,
        default=ACCOUNT_STATUS_ACTIVE,
        db_index=True,
        verbose_name='账户状态',
    )
    account_suspended_until = models.DateTimeField(
        blank=True,
        null=True,
        verbose_name='暂停截止时间',
        help_text='仅“暂停使用”状态需要填写，到期后系统自动恢复。',
    )
    account_restriction_reason = models.CharField(
        max_length=500,
        blank=True,
        default='',
        verbose_name='账户限制原因',
    )
    account_restricted_at = models.DateTimeField(blank=True, null=True, verbose_name='最近账户操作时间')
    account_restricted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='restricted_client_profiles',
        verbose_name='最近操作管理员',
    )
    cumulative_consumption = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='累计有效消费(元)',
    )
    vip_tier = models.ForeignKey(
        VipTier,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='members',
        verbose_name='当前VIP等级',
    )
    vip_updated_at = models.DateTimeField(blank=True, null=True, verbose_name='VIP更新时间')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        from apps.common.gift_opening import gift_opening_write
        removal_write = kwargs.pop('_player_removal_write', False)
        fields = kwargs.get('update_fields')
        if fields is None or set(fields) & {'account_status', 'user', 'user_id', 'player_removed', 'player_removal_reason', 'player_removal_operation_id', 'player_removal_review_after'}:
            with gift_opening_write():
                if self.pk and not removal_write:
                    current = type(self).objects.filter(pk=self.pk).values('player_removed', 'player_removal_reason', 'player_removal_operation_id', 'player_removal_review_after').first()
                    if current:
                        for key, value in current.items():
                            setattr(self, key, value)
                        if self.player_removed:
                            self.player_status = 'none'
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    class Meta:
        db_table = 'client_profiles'
        verbose_name = '客户资料'
        verbose_name_plural = '客户资料列表'
        constraints = [
            models.CheckConstraint(
                check=Q(cumulative_consumption__gte=Decimal('0.00')),
                name='client_consumption_non_negative',
            ),
        ]

    def __str__(self):
        return self.nickname or self.openid


class AccountRestrictionLog(models.Model):
    profile = models.ForeignKey(
        ClientProfile,
        on_delete=models.CASCADE,
        related_name='account_restriction_logs',
        verbose_name='账户',
    )
    from_status = models.CharField(max_length=20, choices=ClientProfile.ACCOUNT_STATUS_CHOICES, verbose_name='原状态')
    to_status = models.CharField(max_length=20, choices=ClientProfile.ACCOUNT_STATUS_CHOICES, verbose_name='新状态')
    suspended_until = models.DateTimeField(blank=True, null=True, verbose_name='暂停截止时间')
    reason = models.CharField(max_length=500, blank=True, default='', verbose_name='操作原因')
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='account_restriction_logs',
        verbose_name='操作管理员',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='操作时间')

    class Meta:
        db_table = 'account_restriction_logs'
        verbose_name = '账户限制记录'
        verbose_name_plural = '账户限制记录'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.profile}：{self.get_from_status_display()} → {self.get_to_status_display()}'


class ClientVipKookRoom(models.Model):
    profile = models.OneToOneField(
        ClientProfile,
        on_delete=models.CASCADE,
        related_name='vip_kook_room',
        verbose_name='老板',
    )
    kook_room_number = models.CharField(
        max_length=100,
        blank=True,
        default='',
        verbose_name='专属KOOK房间号',
    )
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='assigned_vip_kook_rooms',
        verbose_name='配置超管',
    )
    assigned_at = models.DateTimeField(blank=True, null=True, verbose_name='配置时间')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'client_vip_kook_rooms'
        verbose_name = '老板专属KOOK房间'
        verbose_name_plural = '老板专属KOOK房间'
        ordering = ['-updated_at', '-id']

    def __str__(self):
        room_number = self.kook_room_number or '待配置'
        return f'{self.profile} - {room_number}'


class VipUpgradeEvent(models.Model):
    """Append-only consumption upgrade fact; never reconstructed from today's rules."""
    profile = models.ForeignKey(ClientProfile, on_delete=models.PROTECT)
    source = models.OneToOneField('BossConsumptionLedger', on_delete=models.PROTECT)
    from_tier_id_snapshot = models.BigIntegerField(null=True)
    to_tier_id_snapshot = models.BigIntegerField()
    from_tier_name = models.CharField(max_length=50)
    to_tier_name = models.CharField(max_length=50)
    boss_name = models.CharField(max_length=100)
    boss_avatar_url = models.URLField(blank=True, default='')
    occurred_at = models.DateTimeField(db_index=True)

    class Meta:
        db_table = 'vip_upgrade_events'
        ordering = ['-occurred_at', '-pk']


class BossConsumptionLedger(models.Model):
    TYPE_ORDER = 'order'
    TYPE_REFUND = 'refund'
    TYPE_MANUAL = 'manual'
    TYPE_BACKFILL = 'backfill'

    TYPE_CHOICES = [
        (TYPE_ORDER, '订单消费'),
        (TYPE_REFUND, '退款扣减'),
        (TYPE_MANUAL, '人工调整'),
        (TYPE_BACKFILL, '历史补录'),
    ]

    profile = models.ForeignKey(
        ClientProfile,
        on_delete=models.PROTECT,
        related_name='consumption_ledgers',
        verbose_name='老板',
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name='消费变动(元)')
    balance_after = models.DecimalField(max_digits=12, decimal_places=2, verbose_name='变动后累计消费(元)')
    source_type = models.CharField(max_length=20, choices=TYPE_CHOICES, db_index=True, verbose_name='来源')
    order = models.ForeignKey(
        'orders.Order',
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        related_name='boss_consumption_ledgers',
        verbose_name='关联订单',
    )
    reference_id = models.CharField(max_length=64, blank=True, default='', db_index=True, verbose_name='来源编号')
    reason = models.CharField(max_length=500, blank=True, default='', verbose_name='原因/备注')
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='boss_consumption_operations',
        verbose_name='操作管理员',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'boss_consumption_ledgers'
        verbose_name = '老板消费流水'
        verbose_name_plural = '老板消费流水'
        ordering = ['-created_at', '-id']
        constraints = [
            models.CheckConstraint(check=~Q(amount=Decimal('0.00')), name='boss_consumption_amount_non_zero'),
            models.CheckConstraint(
                check=Q(balance_after__gte=Decimal('0.00')),
                name='boss_consumption_balance_non_negative',
            ),
            models.UniqueConstraint(
                fields=('profile', 'source_type', 'reference_id'),
                condition=~Q(reference_id=''),
                name='uniq_boss_consumption_reference',
            ),
        ]

    def __str__(self):
        sign = '+' if self.amount > 0 else ''
        return f'{self.profile} {sign}{self.amount}元'
