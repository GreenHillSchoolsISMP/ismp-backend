from django.core.management.base import BaseCommand
from django.utils import timezone

from ismp.models import Incident, TicketAuditEntry
from ismp.sla_backfill import ACTION_PRIORITY, ACTION_STATUS, backfill_clock
from ismp.sla_config import load_calendar, target_minutes_for


class Command(BaseCommand):
    help = (
        "Give open incidents that predate the working-time SLA clock a "
        "clock rebuilt from their audit history. Resolved and closed "
        "tickets and tickets without a deadline are left alone. Safe to "
        "run twice: tickets that already have a clock are skipped."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would change without saving anything.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        calendar = load_calendar()
        now = timezone.now()

        queryset = (
            Incident.objects.filter(
                deleted_at__isnull=True,
                sla_due_at__isnull=False,
                sla_clock_started_at__isnull=True,
            )
            .exclude(status__in=("RESOLVED", "CLOSED"))
            .order_by("pk")
        )

        counts = {
            "examined": 0,
            "updated": 0,
            "paused": 0,
            "breached_now": 0,
            "skipped_no_target": 0,
        }
        for incident in queryset.iterator():
            counts["examined"] += 1
            target = target_minutes_for(incident.category_id, incident.priority)
            if target is None:
                counts["skipped_no_target"] += 1
                continue

            entries = list(
                TicketAuditEntry.objects.filter(
                    incident=incident,
                    action__in=(ACTION_PRIORITY, ACTION_STATUS),
                )
            )
            values = backfill_clock(incident, entries, target, calendar)

            new_due = values.get("sla_due_at", incident.sla_due_at)
            paused = values["sla_paused_at"] is not None
            if paused:
                counts["paused"] += 1
            elif new_due < now:
                counts["breached_now"] += 1

            if dry_run:
                self.stdout.write(
                    f"{incident.ticket_number} {incident.status}: "
                    f"due {incident.sla_due_at:%Y-%m-%d %H:%M} -> "
                    f"{new_due:%Y-%m-%d %H:%M}"
                    f"{' (paused)' if paused else ''}"
                )
            else:
                Incident.objects.filter(
                    pk=incident.pk, sla_clock_started_at__isnull=True
                ).update(**values)
            counts["updated"] += 1

        prefix = "DRY RUN, nothing saved. " if dry_run else ""
        self.stdout.write(
            f"{prefix}SLA backfill complete: "
            + ", ".join(f"{key}={value}" for key, value in counts.items())
        )