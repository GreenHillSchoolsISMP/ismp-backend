from django.db import migrations


def backfill(apps, schema_editor):
    Entry = apps.get_model("ismp", "TicketAuditEntry")
    batch = []
    rows = Entry.objects.select_related(
        "incident", "service_request", "actor", "actor__profile"
    ).iterator(chunk_size=500)
    for entry in rows:
        if entry.incident_id:
            entry.ticket_number = entry.incident.ticket_number
        elif entry.service_request_id:
            entry.ticket_number = entry.service_request.ticketNumber
        if entry.actor_id:
            profile = getattr(entry.actor, "profile", None)
            entry.actor_name = (
                (profile.full_name if profile else "")
                or entry.actor.get_username()
            )[:150]
            entry.actor_role = profile.role if profile else ""
        batch.append(entry)
        if len(batch) >= 500:
            Entry.objects.bulk_update(
                batch, ["ticket_number", "actor_name", "actor_role"]
            )
            batch = []
    if batch:
        Entry.objects.bulk_update(
            batch, ["ticket_number", "actor_name", "actor_role"]
        )


class Migration(migrations.Migration):
    dependencies = [("ismp", "0064_audit_entry_snapshots")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]