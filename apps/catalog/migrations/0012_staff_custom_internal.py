from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('catalog','0011_alter_package_commission_rate_and_more')]
    operations = [migrations.AlterField(model_name='package',name='selling_mode',field=models.CharField(max_length=30,choices=[('public','普通商城商品'),('player_designated','陪玩师专属商品'),('staff_custom_internal','客服定制内部载体')],default='public',db_index=True,verbose_name='销售方式',help_text='陪玩师专属商品只能由所属陪玩师接受，不会进入公开抢单大厅。'))]
