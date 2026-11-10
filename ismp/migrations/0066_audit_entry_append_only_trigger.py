"""Make ticket audit entries append-only at the database level.

On PostgreSQL, any UPDATE or DELETE on the audit table is rejected, even
raw SQL that bypasses Django. On other databases (local SQLite) this
migration does nothing; the model-level guards still apply there.
"""

from django.db import migrations

TABLE = "ismp_ticketauditentry"
FUNCTION = "ismp_block_audit_entry_changes"
TRIGGER = "ismp_audit_entry_append_only"

CREATE_FUNCTION = f"""
CREATE OR REPLACE FUNCTION {FUNCTION}() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION USING
        ERRCODE = 'restrict_violation',
        MESSAGE = 'Ticket audit entries are append-only: ' || TG_OP || ' is not allowed';
END;
$$ LANGUAGE plpgsql;
"""

CREATE_TRIGGER = f"""
CREATE TRIGGER {TRIGGER}
BEFORE UPDATE OR DELETE ON {TABLE}
FOR EACH ROW EXECUTE FUNCTION {FUNCTION}();
"""


def install_trigger(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(CREATE_FUNCTION)
    schema_editor.execute(f"DROP TRIGGER IF EXISTS {TRIGGER} ON {TABLE};")
    schema_editor.execute(CREATE_TRIGGER)


def remove_trigger(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(f"DROP TRIGGER IF EXISTS {TRIGGER} ON {TABLE};")
    schema_editor.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}();")


class Migration(migrations.Migration):
    dependencies = [("ismp", "0065_backfill_audit_snapshots")]
    operations = [migrations.RunPython(install_trigger, remove_trigger)]