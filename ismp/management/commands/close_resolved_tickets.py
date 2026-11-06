import logging

from django.core.management.base import BaseCommand
from django.utils import timezone

from ismp.ticket_closure import (
    close_ticket,
    due_for_closure,
    due_for_reminder,
    send_closure_reminder,
)
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Send the 24-hour reminder for resolved tickets and close the ones "
        "whose 48-hour confirmation deadline has passed. Safe to repeat."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would happen without changing anything.",
        )

    def handle(self, *args, **options):
        now = timezone.now()
        dry_run = options["dry_run"]
        counts = {
            "incidents_closed": 0,
            "service_requests_closed": 0,
            "reminders_sent": 0,
            "skipped": 0,
            "errors": 0,
        }
        closed_key = {
            KIND_INCIDENT: "incidents_closed",
            KIND_SERVICE: "service_requests_closed",
        }

        for kind in (KIND_INCIDENT, KIND_SERVICE):
            close_ids = due_for_closure(kind, now)
            reminder_ids = due_for_reminder(kind, now)

            if dry_run:
                counts[closed_key[kind]] += len(close_ids)
                counts["reminders_sent"] += len(reminder_ids)
                continue

            for pk in close_ids:
                try:
                    if close_ticket(kind, pk, auto=True, now=now):
                        counts[closed_key[kind]] += 1
                    else:
                        counts["skipped"] += 1
                except Exception:
                    counts["errors"] += 1
                    logger.exception("Could not close %s %s", kind, pk)
                    self.stderr.write(
                        self.style.ERROR(f"Could not close {kind} {pk}.")
                    )

            for pk in reminder_ids:
                try:
                    if send_closure_reminder(kind, pk, now=now):
                        counts["reminders_sent"] += 1
                    else:
                        counts["skipped"] += 1
                except Exception:
                    counts["errors"] += 1
                    logger.exception(
                        "Could not send reminder for %s %s", kind, pk
                    )
                    self.stderr.write(
                        self.style.ERROR(
                            f"Could not send reminder for {kind} {pk}."
                        )
                    )

        self.stdout.write(
            "Resolved ticket closure complete: "
            f"dry_run={dry_run}, "
            f"incidents_closed={counts['incidents_closed']}, "
            f"service_requests_closed={counts['service_requests_closed']}, "
            f"reminders_sent={counts['reminders_sent']}, "
            f"skipped={counts['skipped']}, "
            f"errors={counts['errors']}"
        )