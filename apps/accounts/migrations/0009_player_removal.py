from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounts', '0008_vipupgradeevent')]
    operations = [
        migrations.AddField(model_name='clientprofile', name='player_removed', field=models.BooleanField(default=False, db_index=True, verbose_name='已移除陪玩资格')),
        migrations.AddField(model_name='clientprofile', name='player_removal_reason', field=models.CharField(max_length=2000, blank=True, default='')),
        migrations.AddField(model_name='clientprofile', name='player_removal_operation_id', field=models.UUIDField(null=True, blank=True, editable=False)),
        migrations.AddField(model_name='clientprofile', name='player_removal_review_after', field=models.DateTimeField(null=True, blank=True, editable=False)),
        # Keep old-model INSERTs valid during migration/cutover and code fallback.
        # Django 4.2 removes the temporary AddField defaults after its backfill.
        migrations.RunSQL(
            'ALTER TABLE "client_profiles" ALTER COLUMN "player_removed" SET DEFAULT false',
            reverse_sql='ALTER TABLE "client_profiles" ALTER COLUMN "player_removed" DROP DEFAULT',
        ),
        migrations.RunSQL(
            'ALTER TABLE "client_profiles" ALTER COLUMN "player_removal_reason" SET DEFAULT \'\'',
            reverse_sql='ALTER TABLE "client_profiles" ALTER COLUMN "player_removal_reason" DROP DEFAULT',
        ),
    ]
