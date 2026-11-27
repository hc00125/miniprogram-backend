from django.db import migrations

# No global switch/session flag can bypass these guards. Each projection must
# match an append-only event in this transaction and its ultimately successful
# actor-bound audit. Root completion and legacy earnings/release remain free.
FORWARD = r"""
CREATE FUNCTION staff_renewal_immutable() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'Renewal purchase and adjustment evidence is immutable'; END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_renewal_purchase_immutable BEFORE UPDATE OR DELETE ON staff_console_renewalpurchase
FOR EACH ROW EXECUTE FUNCTION staff_renewal_immutable();
CREATE TRIGGER staff_renewal_event_immutable BEFORE UPDATE OR DELETE ON staff_console_renewaladjustment
FOR EACH ROW EXECUTE FUNCTION staff_renewal_immutable();

CREATE FUNCTION staff_renewal_event_insert() RETURNS trigger AS $$
DECLARE p staff_console_renewalpurchase; o orders; a staff_console_operation; v integer;
BEGIN
 SELECT * INTO p FROM staff_console_renewalpurchase WHERE id=NEW.purchase_id FOR UPDATE;
 SELECT * INTO o FROM orders WHERE id=p.order_id;
 SELECT * INTO a FROM staff_console_operation WHERE id=NEW.operation_id;
 SELECT COALESCE(MAX(version),0)+1 INTO v FROM staff_console_renewaladjustment WHERE purchase_id=p.id;
 IF a.id IS NULL OR a.status<>'pending' OR a.action<>'dispatch.adjust_renewal'
    OR a.target_type<>'order' OR a.target_id<>o.order_no OR NEW.version<>v
    OR a.payload->>'target_hours' IS DISTINCT FROM NEW.after_hours::text
    OR a.payload->'service_unperformed_confirmed' IS DISTINCT FROM 'true'::jsonb
    OR a.payload->'refund_unpaid_confirmed' IS DISTINCT FROM 'true'::jsonb
    OR NEW.transaction_id<>txid_current() OR NEW.before_hours=NEW.after_hours
    OR NEW.after_hours>p.original_hours OR NEW.before_hours<>o.booked_hours
    OR NEW.before_amount<>o.total_amount::numeric OR NEW.after_amount<0
    OR NEW.after_amount<>p.original_amount*NEW.after_hours/p.original_hours
    OR NEW.pending_refund<>p.received_amount-NEW.after_amount THEN
    RAISE EXCEPTION 'Renewal adjustment needs original source, next version and pending audit';
 END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_renewal_event_insert BEFORE INSERT ON staff_console_renewaladjustment
FOR EACH ROW EXECUTE FUNCTION staff_renewal_event_insert();

CREATE FUNCTION staff_renewal_order_guard() RETURNS trigger AS $$
DECLARE p staff_console_renewalpurchase; e staff_console_renewaladjustment;
BEGIN
 SELECT * INTO p FROM staff_console_renewalpurchase WHERE order_id=OLD.id;
 IF NOT FOUND THEN IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF; END IF;
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Adjusted renewal cannot be deleted'; END IF;
 IF (to_jsonb(NEW)-ARRAY['booked_hours','total_amount','status','end_time','duration_minutes','boss_note','kook_room_number','kook_room_updated_at','kook_room_updated_by_id'])
    IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['booked_hours','total_amount','status','end_time','duration_minutes','boss_note','kook_room_number','kook_room_updated_at','kook_room_updated_by_id']) THEN
    RAISE EXCEPTION 'Adjusted renewal original fields cannot be edited';
 END IF;
 IF ROW(NEW.booked_hours,NEW.total_amount,NEW.status) IS DISTINCT FROM ROW(OLD.booked_hours,OLD.total_amount,OLD.status) THEN
    SELECT * INTO e FROM staff_console_renewaladjustment WHERE purchase_id=p.id ORDER BY version DESC LIMIT 1;
    IF e.id IS NULL OR e.transaction_id<>txid_current() OR NEW.booked_hours<>e.after_hours
       OR NEW.total_amount::numeric<>e.after_amount
       OR NEW.status<>(CASE WHEN e.after_hours=0 THEN '已取消' ELSE '已完成' END)
       OR NOT EXISTS(SELECT 1 FROM staff_console_operation WHERE id=e.operation_id AND status='pending') THEN
       RAISE EXCEPTION 'Renewal projection requires a same-transaction audited adjustment';
    END IF;
 END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_renewal_order_guard BEFORE UPDATE OR DELETE ON orders
FOR EACH ROW EXECUTE FUNCTION staff_renewal_order_guard();

CREATE FUNCTION staff_renewal_item_guard() RETURNS trigger AS $$
DECLARE p staff_console_renewalpurchase; e staff_console_renewaladjustment; oid bigint;
BEGIN
 IF TG_OP='INSERT' THEN oid=NEW.order_id; ELSE oid=OLD.order_id; END IF;
 SELECT * INTO p FROM staff_console_renewalpurchase WHERE order_id=oid;
 IF NOT FOUND THEN
    IF TG_OP='UPDATE' AND EXISTS(SELECT 1 FROM staff_console_renewalpurchase WHERE order_id=NEW.order_id) THEN
       RAISE EXCEPTION 'Cannot move an item into adjusted renewal'; END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
 END IF;
 IF TG_OP<>'UPDATE' THEN RAISE EXCEPTION 'Adjusted renewal item cannot be inserted/deleted'; END IF;
 IF (to_jsonb(NEW)-ARRAY['quantity','amount']) IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['quantity','amount']) THEN
    RAISE EXCEPTION 'Adjusted renewal purchase item cannot be edited'; END IF;
 IF ROW(NEW.quantity,NEW.amount) IS DISTINCT FROM ROW(OLD.quantity,OLD.amount) THEN
    SELECT * INTO e FROM staff_console_renewaladjustment WHERE purchase_id=p.id ORDER BY version DESC LIMIT 1;
    IF e.id IS NULL OR e.transaction_id<>txid_current() OR NEW.amount::numeric<>e.after_amount
       OR NEW.quantity<>(p.snapshot->'item'->>'quantity')::numeric*e.after_hours/p.original_hours
       OR NOT EXISTS(SELECT 1 FROM staff_console_operation WHERE id=e.operation_id AND status='pending') THEN
       RAISE EXCEPTION 'Renewal item projection requires a same-transaction audited adjustment';
    END IF;
 END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_renewal_item_guard BEFORE INSERT OR UPDATE OR DELETE ON order_items
FOR EACH ROW EXECUTE FUNCTION staff_renewal_item_guard();

CREATE FUNCTION staff_renewal_receipt_guard() RETURNS trigger AS $$
BEGIN
 IF EXISTS(SELECT 1 FROM staff_console_renewalpurchase WHERE receipt_id=OLD.id) THEN
    RAISE EXCEPTION 'Adjusted renewal original receipt is immutable'; END IF;
 IF TG_OP='DELETE' THEN RETURN OLD; END IF; RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER staff_renewal_receipt_guard BEFORE UPDATE OR DELETE ON dispatch_dispatchreceipt
FOR EACH ROW EXECUTE FUNCTION staff_renewal_receipt_guard();

CREATE FUNCTION staff_renewal_check_final() RETURNS trigger AS $$
DECLARE p staff_console_renewalpurchase; e staff_console_renewaladjustment; a staff_console_operation; o orders; r dispatch_dispatchreceipt;
BEGIN
 IF TG_TABLE_NAME='staff_console_renewalpurchase' THEN
    SELECT * INTO p FROM staff_console_renewalpurchase WHERE id=NEW.id;
    SELECT * INTO e FROM staff_console_renewaladjustment WHERE purchase_id=p.id ORDER BY version DESC LIMIT 1;
 ELSE
    SELECT * INTO e FROM staff_console_renewaladjustment WHERE id=NEW.id;
    SELECT * INTO p FROM staff_console_renewalpurchase WHERE id=e.purchase_id;
 END IF;
 SELECT * INTO a FROM staff_console_operation WHERE id=e.operation_id;
 SELECT * INTO o FROM orders WHERE id=p.order_id;
 SELECT * INTO r FROM dispatch_dispatchreceipt WHERE id=p.receipt_id;
 IF e.id IS NULL OR a.status<>'succeeded' OR a.result->>'adjustment_id' IS DISTINCT FROM e.id::text
    OR a.result->>'adjustment_version' IS DISTINCT FROM e.version::text
    OR a.result->>'after_hours' IS DISTINCT FROM e.after_hours::text
    OR a.result->>'operation_id' IS DISTINCT FROM a.id::text
    OR a.result->>'actor_id' IS DISTINCT FROM a.actor_id::text
    OR a.result->>'renewal_order_no' IS DISTINCT FROM o.order_no
    OR (a.result->>'after_amount_yuan')::numeric IS DISTINCT FROM e.after_amount
    OR a.result->'wage_changes' IS DISTINCT FROM e.wage_changes
    OR p.received_amount<>r.received_amount OR p.original_amount<>p.received_amount
    OR NOT EXISTS(SELECT 1 FROM staff_console_operation orig WHERE orig.id=p.original_operation_id
        AND orig.status='succeeded' AND orig.action='dispatch.renew_order'
        AND orig.id=r.request_key AND orig.request_digest=r.request_digest
        AND orig.result->>'receipt_id'=r.id::text AND orig.result->>'renewal_order_no'=o.order_no
        AND (orig.result->>'received_amount_yuan')::numeric=p.received_amount
        AND (orig.result->>'added_booked_hours')::numeric=p.original_hours) THEN
    RAISE EXCEPTION 'Renewal adjustment cannot commit without complete immutable audit/source';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM staff_console_renewaladjustment WHERE purchase_id=p.id AND version>e.version) THEN
    IF o.booked_hours<>e.after_hours OR o.total_amount::numeric<>e.after_amount
       OR o.status<>(CASE WHEN e.after_hours=0 THEN '已取消' ELSE '已完成' END)
       OR (SELECT count(*) FROM order_items WHERE order_id=o.id)<>1
       OR NOT EXISTS(SELECT 1 FROM order_items i WHERE i.order_id=o.id AND i.amount::numeric=e.after_amount
          AND i.quantity=(p.snapshot->'item'->>'quantity')::numeric*e.after_hours/p.original_hours) THEN
       RAISE EXCEPTION 'Renewal final projection differs from audited event';
    END IF;
 END IF;
 RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER staff_renewal_final_event AFTER INSERT ON staff_console_renewaladjustment
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION staff_renewal_check_final();
CREATE CONSTRAINT TRIGGER staff_renewal_final_purchase AFTER INSERT ON staff_console_renewalpurchase
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION staff_renewal_check_final();
"""
REVERSE = r"""
DROP TRIGGER staff_renewal_final_purchase ON staff_console_renewalpurchase;
DROP TRIGGER staff_renewal_final_event ON staff_console_renewaladjustment;
DROP FUNCTION staff_renewal_check_final();
DROP TRIGGER staff_renewal_receipt_guard ON dispatch_dispatchreceipt;
DROP FUNCTION staff_renewal_receipt_guard();
DROP TRIGGER staff_renewal_item_guard ON order_items;
DROP FUNCTION staff_renewal_item_guard();
DROP TRIGGER staff_renewal_order_guard ON orders;
DROP FUNCTION staff_renewal_order_guard();
DROP TRIGGER staff_renewal_event_insert ON staff_console_renewaladjustment;
DROP FUNCTION staff_renewal_event_insert();
DROP TRIGGER staff_renewal_event_immutable ON staff_console_renewaladjustment;
DROP TRIGGER staff_renewal_purchase_immutable ON staff_console_renewalpurchase;
DROP FUNCTION staff_renewal_immutable();
"""


class Migration(migrations.Migration):
    dependencies = [('staff_console','0009_renewal_adjustments')]
    operations = [migrations.RunSQL(FORWARD,REVERSE)]
