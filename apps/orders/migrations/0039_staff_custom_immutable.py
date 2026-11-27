from django.db import migrations

SQL = """
CREATE FUNCTION staff_custom_purchase_immutable() RETURNS trigger AS $$
BEGIN
  IF OLD.staff_custom_snapshot IS DISTINCT FROM NEW.staff_custom_snapshot THEN
    RAISE EXCEPTION 'staff custom purchase contract is write-once';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_custom_purchase_immutable BEFORE UPDATE OF staff_custom_snapshot ON orders
FOR EACH ROW EXECUTE FUNCTION staff_custom_purchase_immutable();
"""
class Migration(migrations.Migration):
    dependencies=[('orders','0038_staff_custom_snapshot')]
    operations=[migrations.RunSQL(SQL,"DROP TRIGGER staff_custom_purchase_immutable ON orders; DROP FUNCTION staff_custom_purchase_immutable();")]
