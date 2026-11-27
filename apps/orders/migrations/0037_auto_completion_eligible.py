from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('orders', '0036_cancellation_purchase_source')]
    operations = [
        migrations.AddField(model_name='order', name='auto_completion_eligible',
                            field=models.BooleanField(default=False, editable=False)),
        # Existing pre-release writers omit the column when inserting an order.
        migrations.RunSQL('ALTER TABLE orders ALTER COLUMN auto_completion_eligible SET DEFAULT FALSE',
                          'ALTER TABLE orders ALTER COLUMN auto_completion_eligible DROP DEFAULT'),
    ]
