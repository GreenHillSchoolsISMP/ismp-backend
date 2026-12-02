"""Closing resolved tickets (Sprint 5).

A resolved ticket waits for the requester. If they do not respond within
48 hours it closes automatically; at 24 hours they get one reminder.

``close_ticket`` is the single closing operation. Requester confirmation
calls it with ``actor=<user>``; the scheduled job calls it with
``auto=True``. It locks the row and re-checks the status, so whichever
caller gets there second does nothing.
"""

import logging

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from ismp.accounts import (
    create_closure_notification,
    create_closure_reminder_notification,
)
from ismp.audit import record_audit, record_status_change
from ismp.models import Incident, ServiceRequest, TicketAuditEntry, UserProfile
from ismp.ticket_closure_info import (
    ACTION_REQUESTER_CONFIRMED,
    CLOSED,
    CLOSURE_DELAY,
    REMINDER_DELAY,
    RESOLVED,
    closed_by,
    closure_deadline,
)
from ismp.ticket_status import KIND_INCIDENT, UPDATED_FIELD

logger = logging.getLogger(__name__)

AUTO_CLOSE_REASON = (
    "The requester did not respond within 48 hours of resolution."
)

# Stable code the app recognises when a close is refused because it is done.
ALREADY_CLOSED_CODE = "ticket_already_closed"


def _tickets(kind):
    if kind == KIND_INCIDENT:
        return Incident.objects.all()
    return ServiceRequest.objects.filter(ticket_type="SERVICE")


def _lock(kind, pk):
    """The live ticket, row-locked. Binned tickets are never touched."""
    return (
        _tickets(kind)
        .select_for_update()
        .filter(pk=pk, deleted_at__isnull=True)
        .first()
    )


def _resolved(kind):
    return _tickets(kind).filter(
        status=RESOLVED,
        deleted_at__isnull=True,
        resolved_at__isnull=False,
    )


def due_for_closure(kind, now):
    """Primary keys of resolved tickets past their 48-hour deadline."""
    return list(
        _resolved(kind)
        .filter(resolved_at__lte=now - CLOSURE_DELAY)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def due_for_reminder(kind, now):
    """Primary keys of tickets in the 24-48 hour window with no reminder.

    A reminder counts only if it was sent after the latest resolution, so a
    ticket that is reopened and resolved again gets a fresh one.
    """
    return list(
        _resolved(kind)
        .filter(
            resolved_at__lte=now - REMINDER_DELAY,
            resolved_at__gt=now - CLOSURE_DELAY,
        )
        .filter(
            Q(closure_reminder_sent_at__isnull=True)
            | Q(closure_reminder_sent_at__lt=F("resolved_at"))
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _number_and_title(kind, ticket):
    if kind == KIND_INCIDENT:
        return ticket.ticket_number, ticket.title
    return ticket.ticketNumber, ticket.title or ticket.category


def _notification_owner(ticket, preference):
    """Who to notify, or None. Same rules as the status notification."""
    # A report made without signing in has no account to notify.
    owner = ticket.requester
    if owner is None:
        return None
    allowed = (
        UserProfile.objects.filter(user=owner)
        .values_list(preference, flat=True)
        .first()
    )
    return None if allowed is False else owner


def already_closed_payload(kind, ticket):
    """The 409 body for a ticket that has already been closed.

    Only a requester confirmation may say the ticket "has been confirmed and
    closed"; an automatic closure just says it has been closed.
    """
    number = _number_and_title(kind, ticket)[0]
    by = closed_by(kind, ticket)
    if by == "requester":
        detail = f"Ticket {number} has been confirmed and closed."
    else:
        detail = f"Ticket {number} has been closed."
    return {
        "code": ALREADY_CLOSED_CODE,
        "detail": detail,
        "ticket_number": number,
        "closed_by": by,
    }


def mark_closed(ticket, *, now=None):
    """Write the closed state onto a ticket: status and ``closed_at``.

    The only place that sets either field, so a closed ticket can never end
    up with one and not the other. The caller saves.
    """
    ticket.status = CLOSED
    ticket.closed_at = now or timezone.now()
    return ticket


def close_ticket(
    kind,
    pk,
    *,
    actor=None,
    auto=False,
    requester_confirmed=False,
    at_return=False,
    forwarded=False,
    now=None,
):
    """Close a resolved ticket. Returns the ticket, or None if skipped.

    ``at_return`` is for a borrowed item that has just come back: the officer
    who took it back closes the request with it, so nobody has to confirm.
    ``forwarded`` is for a request the officer sent to the procurement
    system: the next step is there, so it closes at once.

    Skipped means the ticket is gone, binned, no longer RESOLVED (already
    closed, or reopened), or, for ``auto``, not yet past its deadline.
    """
    now = now or timezone.now()
    with transaction.atomic():
        ticket = _lock(kind, pk)
        if ticket is None or ticket.status != RESOLVED:
            return None
        if auto and (
            ticket.resolved_at is None
            or now < ticket.resolved_at + CLOSURE_DELAY
        ):
            return None

        mark_closed(ticket, now=now)
        ticket.save(
            update_fields=["status", "closed_at", UPDATED_FIELD[kind]]
        )

        # Every closure records the transition, so the progress tracker
        # and the updates timeline keep a complete status history.
        record_status_change(kind, ticket, actor, RESOLVED, CLOSED, now)

        # A second entry says who or why.
        if auto:
            record_audit(
                kind,
                ticket,
                None,
                TicketAuditEntry.ACTION_AUTO_CLOSED,
                field="status",
                old_value=RESOLVED,
                new_value=CLOSED,
                reason=AUTO_CLOSE_REASON,
                created_at=now,
            )
        elif at_return:
            record_audit(
                kind,
                ticket,
                actor,
                TicketAuditEntry.ACTION_CLOSED_AT_RETURN,
                field="status",
                old_value=RESOLVED,
                new_value=CLOSED,
                reason="The item was returned and the request closed with it.",
                created_at=now,
            )
        elif forwarded:
            record_audit(
                kind,
                ticket,
                actor,
                TicketAuditEntry.ACTION_FORWARDED_TO_PROCUREMENT,
                field="status",
                old_value=RESOLVED,
                new_value=CLOSED,
                reason="Sent to the procurement system and closed.",
                created_at=now,
            )
        elif requester_confirmed:
            record_audit(
                kind,
                ticket,
                actor,
                ACTION_REQUESTER_CONFIRMED,
                field="status",
                old_value=RESOLVED,
                new_value=CLOSED,
                created_at=now,
            )

        owner = _notification_owner(ticket, "notify_ticket_updates")
        if owner is not None:
            number, title = _number_and_title(kind, ticket)
            create_closure_notification(owner, number, title, auto=auto)
    return ticket


def send_closure_reminder(kind, pk, *, now=None):
    """Send the one reminder. Returns True if this call sent it."""
    now = now or timezone.now()
    with transaction.atomic():
        ticket = _lock(kind, pk)
        if (
            ticket is None
            or ticket.status != RESOLVED
            or ticket.resolved_at is None
        ):
            return False
        if now < ticket.resolved_at + REMINDER_DELAY:
            return False
        if now >= ticket.resolved_at + CLOSURE_DELAY:
            return False  # too late; the closure step handles it
        if (
            ticket.closure_reminder_sent_at is not None
            and ticket.closure_reminder_sent_at >= ticket.resolved_at
        ):
            return False

        owner = _notification_owner(ticket, "notify_reminders")
        if owner is not None:
            number, title = _number_and_title(kind, ticket)
            create_closure_reminder_notification(
                owner, number, title, closure_deadline(ticket)
            )

        # Stamped even if the requester opted out, so it is never retried.
        # update_fields leaves "last updated" alone.
        ticket.closure_reminder_sent_at = now
        ticket.save(update_fields=["closure_reminder_sent_at"])
    return True