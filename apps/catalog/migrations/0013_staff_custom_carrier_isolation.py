from django.db import migrations,models
from django.db.models import Q

SQL="""
CREATE FUNCTION staff_custom_carrier_identity() RETURNS trigger AS $$
BEGIN
 IF (OLD.selling_mode='staff_custom_internal' OR NEW.selling_mode='staff_custom_internal') AND
    (OLD.selling_mode,OLD.group_id,OLD.product_type,OLD.requires_escort_qualification) IS DISTINCT FROM
    (NEW.selling_mode,NEW.group_id,NEW.product_type,NEW.requires_escort_qualification) THEN
   RAISE EXCEPTION 'internal custom carrier cannot be reclassified';
 END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_custom_carrier_identity BEFORE UPDATE ON packages
FOR EACH ROW EXECUTE FUNCTION staff_custom_carrier_identity();
"""
class Migration(migrations.Migration):
    dependencies=[('catalog','0012_staff_custom_internal')]
    operations=[
      migrations.AddConstraint(model_name='package',constraint=models.CheckConstraint(check=~Q(selling_mode='staff_custom_internal') | Q(is_active=False,owner_player__isnull=True,package_family__isnull=True,group__isnull=False,is_custom=False,base_price=0),name='staff_custom_carrier_isolated')),
      migrations.AddConstraint(model_name='package',constraint=models.UniqueConstraint(fields=['group','product_type','requires_escort_qualification'],condition=Q(selling_mode='staff_custom_internal'),name='staff_custom_carrier_unique')),
      migrations.RunSQL(SQL,'DROP TRIGGER staff_custom_carrier_identity ON packages; DROP FUNCTION staff_custom_carrier_identity();'),
    ]
