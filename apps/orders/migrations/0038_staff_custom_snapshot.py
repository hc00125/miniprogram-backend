from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('orders','0037_auto_completion_eligible')]
    operations = [
        migrations.AddField(model_name='order',name='staff_custom_snapshot',field=models.JSONField(default=dict,blank=True,editable=False)),
        migrations.RunSQL("ALTER TABLE orders ALTER COLUMN staff_custom_snapshot SET DEFAULT '{}'::jsonb",migrations.RunSQL.noop),
    ]
