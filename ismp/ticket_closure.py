"""Closing resolved tickets (Sprint 5).

A resolved ticket waits for the requester. If they do not respond within
48 hours it closes automatically; at 24 hours they get one reminder.

``close_ticket`` is the single closing operation. Requester confirmation
calls it with ``actor=<user>``; the scheduled job calls it with
``auto=True``. It locks the row and re-checks the status, so whichever
caller gets there second does nothing.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from ismp.accounts import (
    create_closure_notification,
    create_closure_reminder_notification,
    get_default_user,
)
from ismp.audit import record_audit, record_status_change
from ismp.models import Incident, ServiceRequest, TicketAuditEntry, UserProfile
from ismp.ticket_closure_info import (
    ACTION_REQUESTER_CONFIRMED,
    CLOSED,
    CLOSURE_DELAY,
    REMINDER_DELAY,
    RESOLVED,
    closure_deadline,
)
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE, UPDATED_FIELD

logger = logging.getLogger(__name__)

AUTO_CLOSE_REASON = (
    "The requester did not respond within 48 hours of resolution."
)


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
    if ticket.requester is None and settings.ISMP_AUTH_ENFORCED:
        return None
    owner = ticket.requester or get_default_user()
    allowed = (
        UserProfile.objects.filter(user=owner)
        .values_list(preference, flat=True)
        .first()
    )
    return None if allowed is False else owner


def close_ticket(
    kind, pk, *, actor=None, auto=False, requester_confirmed=False, now=None
):
    """Close a resolved ticket. Returns the ticket, or None if skipped.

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

        ticket.status = CLOSED
        ticket.closed_at = now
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