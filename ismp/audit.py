"""Helpers for the ticket audit trail.

Entries are append-only: this module only ever creates them. Other stories
(status changes, reassignment, priority changes) can reuse ``record_audit``.
"""

from ismp.models import TicketAuditEntry
from ismp.status_email import notify_status_change

PENDING_PARTS = "PENDING_PARTS"
MAX_HOLD_REASON_LENGTH = 1000


def validate_status_transition_reason(old_status, new_status, reason=""):
    """Normalize and validate requester-visible hold reasons for transitions."""

    if new_status != PENDING_PARTS or old_status == PENDING_PARTS:
        return ""

    normalized = (reason or "").strip()
    if not normalized:
        raise ValueError("A hold reason is required when putting a ticket on hold.")
    if len(normalized) > MAX_HOLD_REASON_LENGTH:
        raise ValueError(
            f"A hold reason cannot exceed {MAX_HOLD_REASON_LENGTH} characters."
        )
    return normalized


def record_audit(
    kind,
    ticket,
    actor,
    action,
    field="",
    old_value="",
    new_value="",
    reason="",
    created_at=None,
):
    """Record one change to a ticket.

    ``kind`` is "incident" or "service", as returned by ``find_ticket``.
    Call this inside the same ``transaction.atomic()`` block as the change
    it describes, so the change and its log entry succeed or fail together.
    """

    if kind == "incident":
        owner = {"incident": ticket}
    elif kind == "service":
        owner = {"service_request": ticket}
    else:
        raise ValueError(f"Unsupported ticket kind: {kind!r}")

    entry = TicketAuditEntry.objects.create(
        actor=actor,
        action=action,
        field=field,
        old_value=old_value or "",
        new_value=new_value or "",
        reason=reason,
        **owner,
    )
    if created_at is not None:
        TicketAuditEntry.objects.filter(pk=entry.pk).update(
            created_at=created_at
        )
        entry.created_at = created_at
    return entry


def record_status_history_started(kind, ticket, initial_status=None):
    """Mark the beginning of complete, tracked status history for a ticket."""

    created_at = (
        ticket.created_at if kind == "incident" else ticket.createdAt
    )
    return record_audit(
        kind,
        ticket,
        actor=None,
        action=TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED,
        field="status",
        new_value=(
            ticket.status if initial_status is None else initial_status
        ),
        created_at=created_at,
    )


def record_status_change(
    kind,
    ticket,
    actor,
    old_status,
    new_status,
    at,
    requester_visible_reason="",
):
    """Record a transition and its explicitly requester-visible reason."""

    reason = validate_status_transition_reason(
        old_status,
        new_status,
        requester_visible_reason,
    )
    entry = record_audit(
        kind,
        ticket,
        actor,
        TicketAuditEntry.ACTION_STATUS_CHANGED,
        field="status",
        old_value=old_status,
        new_value=new_status,
        reason=reason,
        created_at=at,
    )
    notify_status_change(kind, ticket, entry)
    return entry