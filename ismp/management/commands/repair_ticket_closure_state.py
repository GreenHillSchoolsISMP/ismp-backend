"""Repair tickets whose stored status and ``closed_at`` disagree.

Before closing went through one shared writer, the Django admin could put a
ticket into CLOSED without stamping ``closed_at``, and a reopened ticket kept
the ``closed_at`` from its previous cycle. Either way the screens could still
say "Resolved - Awaiting Confirmation" for a ticket that is closed, or show a
closing date for a ticket that is being worked on again.

Safe to repeat: once a ticket agrees with itself it is left alone. It only
reports until ``--apply`` is given.
"""

from django.core.management.base import BaseCommand
from django.utils import timezone

from ismp.models import Incident, ServiceRequest, TicketAuditEntry
from ismp.ticket_closure import mark_closed
from ismp.ticket_closure_info import ACTION_REQUESTER_CONFIRMED, RESOLVED
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE

CLOSING_ACTIONS = (
    TicketAuditEntry.ACTION_AUTO_CLOSED,
    ACTION_REQUESTER_CONFIRMED,
)

TICKETS = (
    (KIND_INCIDENT, Incident),
    (KIND_SERVICE, ServiceRequest),
)

CLOSED_WITHOUT_DATE = "closed_without_date"
CLOSED_WITHOUT_STATUS = "closed_without_status"
STALE_CLOSED_AT = "stale_closed_at"


def _closing_time(kind, ticket):
    """When the ticket was closed, from its audit trail, or its last edit."""

    key = "incident" if kind == KIND_INCIDENT else "service_request"
    closed_at = (
        TicketAuditEntry.objects.filter(**{key: ticket})
        .filter(action__in=CLOSING_ACTIONS)
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    return (
        closed_at
        or getattr(ticket, "updated_at", None)
        or getattr(ticket, "updatedAt", None)
        or timezone.now()
    )


def _problem(ticket):
    """Which repair the ticket needs, or None if it already agrees."""

    if ticket.closed_at is None:
        return CLOSED_WITHOUT_DATE if ticket.status == "CLOSED" else None
    if ticket.status == "CLOSED":
        return None
    if ticket.status == RESOLVED and (
        ticket.resolved_at is None or ticket.closed_at >= ticket.resolved_at
    ):
        return CLOSED_WITHOUT_STATUS
    return STALE_CLOSED_AT


def _number(kind, ticket):
    if kind == KIND_INCIDENT:
        return ticket.ticket_number
    return ticket.ticketNumber


class Command(BaseCommand):
    help = (
        "Repair tickets whose status and closed_at disagree. Reports only "
        "unless --apply is given. Safe to repeat."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the repairs. Without it nothing is changed.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report only. This is the default.",
        )

    def handle(self, *args, **options):
        apply = options["apply"] and not options["dry_run"]
        counts = {}

        for kind, model in TICKETS:
            for ticket in model.objects.filter(deleted_at__isnull=True):
                problem = _problem(ticket)
                if problem is None:
                    continue
                counts[problem] = counts.get(problem, 0) + 1
                number = _number(kind, ticket)
                self.stdout.write(f"{number}: {problem}")
                if not apply:
                    continue
                if problem == CLOSED_WITHOUT_DATE:
                    mark_closed(ticket, now=_closing_time(kind, ticket))
                    ticket.save(update_fields=["status", "closed_at"])
                elif problem == CLOSED_WITHOUT_STATUS:
                    mark_closed(ticket, now=ticket.closed_at)
                    ticket.save(update_fields=["status", "closed_at"])
                else:
                    ticket.closed_at = None
                    ticket.save(update_fields=["closed_at"])

        repaired = sum(counts.values())
        self.stdout.write(
            "Ticket closure state repair complete: "
            f"applied={apply}, "
            f"needing_repair={repaired}, "
            f"closed_without_date={counts.get(CLOSED_WITHOUT_DATE, 0)}, "
            f"closed_without_status={counts.get(CLOSED_WITHOUT_STATUS, 0)}, "
            f"stale_closed_at={counts.get(STALE_CLOSED_AT, 0)}"
        )
