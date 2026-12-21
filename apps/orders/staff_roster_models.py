"""Staff-controlled roster audit. Only opt-in orders acquire these rows."""
from django.conf import settings
from django.db import models


class StaffRosterChange(models.Model):
    order = models.ForeignKey('orders.Order', on_delete=models.PROTECT, related_name='staff_roster_changes')
    outgoing = models.ForeignKey('orders.OrderPlayer', on_delete=models.PROTECT, related_name='staff_outgoing_changes')
    incoming = models.ForeignKey('orders.OrderPlayer', on_delete=models.PROTECT, related_name='staff_incoming_changes')
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    operator_name = models.CharField(max_length=150)
    reason = models.CharField(max_length=300)
    effective_at = models.DateTimeField()
    effective_seconds = models.PositiveBigIntegerField()
    timer_snapshot = models.JSONField(default=dict)

class StaffServiceSegment(models.Model):
    order = models.ForeignKey('orders.Order', on_delete=models.PROTECT, related_name='staff_service_segments')
    member = models.OneToOneField('orders.OrderPlayer', on_delete=models.PROTECT, related_name='staff_service_segment')
    slot_index = models.PositiveIntegerField()
    original_member_id = models.PositiveBigIntegerField()
    start_seconds = models.PositiveBigIntegerField(default=0)
    end_seconds = models.PositiveBigIntegerField(null=True)
    started_at = models.DateTimeField(null=True)
    ended_at = models.DateTimeField(null=True)
    commission_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    commission_sources_snapshot = models.JSONField(default=list, editable=False)
    gross_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    commission_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    net_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    earning = models.ForeignKey('earnings.PlayerEarning', on_delete=models.PROTECT, null=True)

    class Meta:
        constraints = [models.CheckConstraint(check=models.Q(end_seconds__isnull=True) | models.Q(end_seconds__gte=models.F('start_seconds')), name='staff_segment_forward')]
