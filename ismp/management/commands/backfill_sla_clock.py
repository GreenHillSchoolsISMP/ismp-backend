from datetime import timedelta
from types import SimpleNamespace

from django.core.management.base import BaseCommand
from django.utils import timezone

from ismp.models import Incident, ServiceRequest, TicketAuditEntry
from ismp.sla_backfill import ACTION_PRIORITY, ACTION_STATUS, backfill_clock
from ismp.sla_calendar import add_working_time
from ismp.sla_config import load_calendar, target_minutes_for
from ismp.sla_service import priority_for_urgency


def _fmt(moment):
    return f"{moment:%Y-%m-%d %H:%M}" if moment else "none"


class Command(BaseCommand):
    help = (
        "Give open tickets that predate the working-time SLA clock a clock "
        "rebuilt from their audit history. Incidents without a deadline and "
        "resolved or closed tickets are left alone. Service requests had no "
        "SLA before, so each open one gets a clock from its creation time. "
        "Safe to run twice: tickets that already have a clock are skipped."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would change without saving anything.",
        )
        parser.add_argument(
            "--kind",
            choices=("incident", "service", "both"),
            default="incident",
            help="Which tickets to backfill (default: incident).",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        names = (
            ("incident", "service")
            if options["kind"] == "both"
            else (options["kind"],)
        )
        calendar = load_calendar()
        now = timezone.now()
        prefix = "DRY RUN, nothing saved. " if dry_run else ""

        for name in names:
            counts = self._backfill(name, calendar, now, dry_run)
            self.stdout.write(
                f"{prefix}SLA backfill ({name}) complete: "
                + ", ".join(f"{key}={value}" for key, value in counts.items())
            )

    def _backfill(self, name, calendar, now, dry_run):
        counts = {
            "examined": 0,
            "updated": 0,
            "paused": 0,
            "breached_now": 0,
            "skipped_no_target": 0,
        }
        if name == "incident":
            model = Incident
            queryset = Incident.objects.filter(
                deleted_at__isnull=True,
                sla_due_at__isnull=False,
                sla_clock_started_at__isnull=True,
            ).exclude(status__in=("RESOLVED", "CLOSED"))
        else:
            model = ServiceRequest
            queryset = ServiceRequest.objects.filter(
                deleted_at__isnull=True,
                ticket_type="SERVICE",
                sla_clock_started_at__isnull=True,
            ).exclude(status="RESOLVED")

        for ticket in queryset.order_by("pk").iterator():
            counts["examined"] += 1

            if name == "incident":
                number = ticket.ticket_number
                subject = ticket
                priority = ticket.priority
                category_id = ticket.category_id
                owner = {"incident": ticket}
            else:
                number = ticket.ticketNumber
                subject = SimpleNamespace(
                    status=ticket.status,
                    created_at=ticket.createdAt,
                    updated_at=ticket.updatedAt,
                )
                priority = priority_for_urgency(ticket.urgency)
                category_id = None
                owner = {"service_request": ticket}

            target = (
                target_minutes_for(category_id, priority) if priority else None
            )
            if target is None:
                counts["skipped_no_target"] += 1
                continue

            entries = list(
                TicketAuditEntry.objects.filter(
                    action__in=(ACTION_PRIORITY, ACTION_STATUS), **owner
                )
            )
            values = backfill_clock(subject, entries, target, calendar)

            paused = values["sla_paused_at"] is not None
            if paused and "sla_due_at" not in values and ticket.sla_due_at is None:
                values["sla_due_at"] = add_working_time(
                    values["sla_paused_at"],
                    timedelta(seconds=values["sla_remaining_seconds"]),
                    calendar,
                )

            old_due = ticket.sla_due_at
            new_due = values.get("sla_due_at", old_due)
            if paused:
                counts["paused"] += 1
            elif new_due < now:
                counts["breached_now"] += 1

            if dry_run:
                self.stdout.write(
                    f"{number} {ticket.status}: due {_fmt(old_due)} -> "
                    f"{_fmt(new_due)}{' (paused)' if paused else ''}"
                )
            else:
                model.objects.filter(
                    pk=ticket.pk, sla_clock_started_at__isnull=True
                ).update(**values)
            counts["updated"] += 1
        return counts