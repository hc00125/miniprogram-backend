from django.conf import settings
from django.db import models

class StaffAccount(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='staff_account')
    display_name = models.CharField(max_length=100)
    enabled = models.BooleanField(default=True)
    permissions = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

class Operation(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='staff_operations')
    actor_name = models.CharField(max_length=100)
    action = models.CharField(max_length=100)
    target_type = models.CharField(max_length=100)
    target_id = models.CharField(max_length=128)
    request_digest = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    reason = models.TextField()
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    result = models.JSONField(default=dict)
    external_receipt_no = models.CharField(max_length=128, blank=True, default='')
    order_no = models.CharField(max_length=128, blank=True, default='')
    evidence_ids = models.JSONField(default=list)
    evidence = models.ManyToManyField('Evidence', through='OperationEvidence', related_name='operations')
    status = models.CharField(max_length=20, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True)

class LoginThrottle(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    failures = models.PositiveIntegerField(default=0)
    window_started_at = models.DateTimeField()

class Evidence(models.Model):
    id = models.UUIDField(primary_key=True, default=__import__('uuid').uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name='staff_evidence')
    purpose = models.CharField(max_length=100)
    storage_name = models.CharField(max_length=80, unique=True)
    mime = models.CharField(max_length=30)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

class OperationEvidence(models.Model):
    operation = models.ForeignKey(Operation,on_delete=models.PROTECT)
    evidence = models.ForeignKey(Evidence,on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=('operation','evidence'),name='staff_operation_evidence_unique')]

from .renewal_models import RenewalPurchase, RenewalAdjustment  # noqa: E402,F401
