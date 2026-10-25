"""Helpers for the ticket audit trail.

Entries are append-only: this module only ever creates them. Other stories
(status changes, reassignment, priority changes) can reuse ``record_audit``.
"""

from ismp.models import TicketAuditEntry


def record_audit(
    kind,
    ticket,
    actor,
    action,
    field="",
    old_value="",
    new_value="",
    reason="",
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

    return TicketAuditEntry.objects.create(
        actor=actor,
        action=action,
        field=field,
        old_value=old_value or "",
        new_value=new_value or "",
        reason=reason,
        **owner,
    )