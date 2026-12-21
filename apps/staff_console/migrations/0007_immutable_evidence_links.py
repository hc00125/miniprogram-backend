from django.db import migrations

FORWARD = """
CREATE FUNCTION staff_console_immutable_evidence_link() RETURNS trigger AS $$
DECLARE protected boolean;
BEGIN
    IF TG_OP IN ('UPDATE','DELETE') THEN
        SELECT status = 'succeeded' INTO protected FROM staff_console_operation WHERE id = OLD.operation_id;
        IF protected THEN RAISE EXCEPTION 'Completed staff evidence association is immutable'; END IF;
    END IF;
    IF TG_OP IN ('INSERT','UPDATE') THEN
        SELECT status = 'succeeded' INTO protected FROM staff_console_operation WHERE id = NEW.operation_id;
        IF protected THEN RAISE EXCEPTION 'Completed staff evidence association is immutable'; END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_console_immutable_evidence_link_trigger
BEFORE INSERT OR UPDATE OR DELETE ON staff_console_operationevidence
FOR EACH ROW EXECUTE FUNCTION staff_console_immutable_evidence_link();
"""
REVERSE = """
DROP TRIGGER staff_console_immutable_evidence_link_trigger ON staff_console_operationevidence;
DROP FUNCTION staff_console_immutable_evidence_link();
"""

class Migration(migrations.Migration):
    dependencies = [('staff_console', '0006_operationevidence_operation_evidence_and_more')]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
