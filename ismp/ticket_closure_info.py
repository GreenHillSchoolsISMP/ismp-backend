"""Closure and reopen facts shown in API payloads (Sprint 5)."""

from datetime import timedelta

from django.db.models import Exists, OuterRef, Q

from ismp.models import TicketAuditEntry

RESOLVED = "RESOLVED"
CLOSED = "CLOSED"
REMINDER_DELAY = timedelta(hours=24)
CLOSURE_DELAY = timedelta(hours=48)

ACTION_REQUESTER_CONFIRMED = "REQUESTER_CONFIRMED"
ACTION_REQUESTER_REOPENED = "REQUESTER_REOPENED"

# A ticket was reopened when a requester said so, or when it left RESOLVED
# for a working status.
REOPEN_Q = Q(action=ACTION_REQUESTER_REOPENED) | Q(
    action=TicketAuditEntry.ACTION_STATUS_CHANGED,
    old_value=RESOLVED,
    new_value__in=("OPEN", "IN_PROGRESS", "PENDING", "PENDING_PARTS", "REOPENED"),
)


def closure_deadline(ticket):
    """When a resolved ticket closes automatically, or None."""
    if ticket.status != RESOLVED or ticket.resolved_at is None:
        return None
    return ticket.resolved_at + CLOSURE_DELAY


def closure_fields(ticket):
    """Closure facts that need no extra query."""
    reminder = ticket.closure_reminder_sent_at
    if (
        ticket.status != RESOLVED
        or reminder is None
        or ticket.resolved_at is None
        or reminder < ticket.resolved_at
    ):
        reminder = None
    return {
        "closure_deadline_at": closure_deadline(ticket),
        "closure_reminder_sent_at": reminder,
        "closed_at": ticket.closed_at,
    }


def _owner(kind, ticket):
    key = "incident" if kind == "incident" else "service_request"
    return {key: ticket}


def annotate_reopened(queryset, kind):
    """Add ``was_reopened`` to a ticket queryset without extra queries."""
    key = "incident" if kind == "incident" else "service_request"
    entries = TicketAuditEntry.objects.filter(
        **{key: OuterRef("pk")}
    ).filter(REOPEN_Q)
    return queryset.annotate(was_reopened=Exists(entries))


def was_reopened(kind, ticket):
    """One-ticket version, for detail views (one query)."""
    return TicketAuditEntry.objects.filter(
        **_owner(kind, ticket)
    ).filter(REOPEN_Q).exists()


def closed_by(kind, ticket):
    """'auto', 'return', 'procurement', 'requester', or None while not closed."""
    if ticket.status != CLOSED:
        return None
    actions = set(
        TicketAuditEntry.objects.filter(
            **_owner(kind, ticket),
            action__in=(
                TicketAuditEntry.ACTION_AUTO_CLOSED,
                TicketAuditEntry.ACTION_CLOSED_AT_RETURN,
                TicketAuditEntry.ACTION_FORWARDED_TO_PROCUREMENT,
            ),
        ).values_list("action", flat=True)
    )
    if TicketAuditEntry.ACTION_AUTO_CLOSED in actions:
        return "auto"
    if TicketAuditEntry.ACTION_CLOSED_AT_RETURN in actions:
        return "return"
    if TicketAuditEntry.ACTION_FORWARDED_TO_PROCUREMENT in actions:
        return "procurement"
    return "requester"

def requester_reopen_count(kind, ticket):
    """How many times the requester has reopened this ticket."""
    return TicketAuditEntry.objects.filter(
        **_owner(kind, ticket), action=ACTION_REQUESTER_REOPENED
    ).count()