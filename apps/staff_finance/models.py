from django.db import models


class ReceiptClaim(models.Model):
    """Manual evidence index; does not assert a provider verified any payment."""
    external_receipt_no = models.CharField(max_length=128)
    direction = models.CharField(max_length=6, choices=[('credit', '加钻'), ('debit', '扣钻')])
    operation = models.OneToOneField('staff_console.Operation', on_delete=models.PROTECT, related_name='finance_receipt_claim')
    ledger = models.OneToOneField('wallet.ClientWalletLedger', on_delete=models.PROTECT, related_name='staff_receipt_claim')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('external_receipt_no', 'direction'), name='staff_finance_receipt_direction_unique')]
