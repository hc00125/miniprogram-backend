"""Immutable original purchases and append-only duration adjustment events."""
from django.db import models


class RenewalPurchase(models.Model):
    order = models.OneToOneField('orders.Order', on_delete=models.PROTECT, related_name='renewal_purchase')
    root = models.ForeignKey('orders.Order', on_delete=models.PROTECT, related_name='renewal_purchases')
    original_operation = models.OneToOneField('staff_console.Operation', on_delete=models.PROTECT)
    receipt = models.OneToOneField('dispatch.DispatchReceipt', on_delete=models.PROTECT)
    original_hours = models.PositiveIntegerField()
    original_amount = models.DecimalField(max_digits=12, decimal_places=2)
    received_amount = models.DecimalField(max_digits=12, decimal_places=2)
    snapshot = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        permissions = [('adjust_renewals', '调整续单目标时长')]


class RenewalAdjustment(models.Model):
    purchase = models.ForeignKey(RenewalPurchase, on_delete=models.PROTECT, related_name='adjustments')
    operation = models.OneToOneField('staff_console.Operation', on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    before_hours = models.PositiveIntegerField()
    after_hours = models.PositiveIntegerField()
    before_amount = models.DecimalField(max_digits=12, decimal_places=2)
    after_amount = models.DecimalField(max_digits=12, decimal_places=2)
    pending_refund = models.DecimalField(max_digits=12, decimal_places=2)
    wage_changes = models.JSONField(default=list)
    service_proof = models.JSONField(default=dict)
    transaction_id = models.BigIntegerField(editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('purchase', 'version'), name='unique_renewal_adjustment_version')]
        ordering = ('version',)
