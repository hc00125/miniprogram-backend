from django.db import migrations

FORWARD = """
CREATE FUNCTION staff_console_immutable_audited_evidence() RETURNS trigger AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM staff_console_operationevidence link
        JOIN staff_console_operation operation ON operation.id = link.operation_id
        WHERE link.evidence_id = OLD.id AND operation.status = 'succeeded'
    ) THEN
        RAISE EXCEPTION 'Audited staff evidence metadata is immutable';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_console_immutable_audited_evidence_trigger
BEFORE UPDATE OR DELETE ON staff_console_evidence
FOR EACH ROW EXECUTE FUNCTION staff_console_immutable_audited_evidence();
"""
REVERSE = """
DROP TRIGGER staff_console_immutable_audited_evidence_trigger ON staff_console_evidence;
DROP FUNCTION staff_console_immutable_audited_evidence();
"""

class Migration(migrations.Migration):
    dependencies = [('staff_console', '0007_immutable_evidence_links')]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
