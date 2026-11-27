from django.db import migrations

FORWARD = """
CREATE FUNCTION staff_console_immutable_operation() RETURNS trigger AS $$
BEGIN
    IF OLD.status = 'succeeded' THEN
        RAISE EXCEPTION 'Completed staff operation is immutable';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_console_immutable_operation_trigger
BEFORE UPDATE OR DELETE ON staff_console_operation
FOR EACH ROW EXECUTE FUNCTION staff_console_immutable_operation();
"""
REVERSE = """
DROP TRIGGER staff_console_immutable_operation_trigger ON staff_console_operation;
DROP FUNCTION staff_console_immutable_operation();
"""

class Migration(migrations.Migration):
    dependencies = [('staff_console', '0002_operation')]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
