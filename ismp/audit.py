"""Helpers for the ticket audit trail.

Entries are append-only: this module only ever creates them. Other stories
(status changes, reassignment, priority changes) can reuse ``record_audit``.
"""

import logging

from ismp.models import (
    SCOPE_CAMPUS,
    SCOPE_DEPARTMENT,
    SCOPE_SCHOOL,
    TicketAuditEntry,
)
from ismp.status_email import notify_status_change

logger = logging.getLogger(__name__)

PENDING_PARTS = "PENDING_PARTS"
MAX_HOLD_REASON_LENGTH = 1000


def _short(value):
    return (value or "")[:150]


def _placement_labels(placement):
    """Campus, school and department names for one placement.

    The location is read through the offering, because that is where a campus
    or school placement keeps it: the placement row deliberately has no campus
    or department column of its own to disagree with.
    """

    if placement is None:
        return "", "", ""
    if placement.scope_kind == SCOPE_SCHOOL:
        offering = placement.school_offering
        if offering is None:
            return "", "", ""
        school = offering.school
        campus = school.campus if school is not None else None
        return (
            _short(campus.name if campus is not None else ""),
            _short(school.name if school is not None else ""),
            _short(offering.department.name),
        )
    if placement.scope_kind == SCOPE_CAMPUS:
        offering = placement.campus_offering
        if offering is None:
            return "", "", ""
        return (
            _short(offering.campus.name),
            "",
            _short(offering.department.name),
        )
    if placement.scope_kind == SCOPE_DEPARTMENT:
        department = placement.department
        return "", "", _short(department.name if department is not None else "")
    return "", "", ""


def _context_snapshot(actor):
    """The authorization facts behind this action.

    ``actor_role`` reads "Department Head" and cannot say which department, and
    it comes from a profile column that is no longer an authority. These values
    come from the live context row instead, so an entry written by somebody
    acting as a campus supervisor records the campus.

    Returns ``{}`` when the placement engine is off or the account has no live
    context. An audit snapshot must never stop a ticket from being saved.
    """

    from ismp import access

    if actor is None or not access.placements_enabled():
        return {}
    try:
        context = access.live_context_row(actor)
        if context is None:
            return {}
        placement = context.placement
        campus, school, department = _placement_labels(placement)
        return {
            "actor_role_code": context.role_code,
            "actor_scope": _acting_scope_kind(context, placement),
            "actor_campus": campus,
            "actor_school": school,
            "actor_department": department,
            "actor_source": placement.source if placement is not None else "",
        }
    except Exception:  # pragma: no cover - a snapshot is never worth a failure
        logger.exception("Could not snapshot the acting context for an audit entry")
        return {}


def _acting_scope_kind(context, placement):
    """ONE names its placement; ALL spans every placement of the role."""

    if placement is not None:
        return placement.scope_kind
    from ismp import access

    try:
        kinds = {
            ref.scope_kind
            for ref in access.live_placements(context.user, context.role_code)
        }
    except Exception:  # pragma: no cover - defensive
        return ""
    if len(kinds) == 1:
        return kinds.pop()
    return "MIXED" if kinds else ""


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
        ticket_number = ticket.ticket_number
    elif kind == "service":
        owner = {"service_request": ticket}
        ticket_number = ticket.ticketNumber
    else:
        raise ValueError(f"Unsupported ticket kind: {kind!r}")

    # Snapshot who acted, so the entry stays readable even if the
    # user's profile changes later.
    actor_name = ""
    actor_role = ""
    if actor is not None:
        profile = getattr(actor, "profile", None)
        actor_name = (
            (profile.full_name if profile is not None else "")
            or actor.get_username()
        )[:150]
        actor_role = profile.role if profile is not None else ""

    extra = {"created_at": created_at} if created_at is not None else {}

    entry = TicketAuditEntry.objects.create(
        actor=actor,
        actor_name=actor_name,
        actor_role=actor_role,
        ticket_number=ticket_number,
        action=action,
        field=field,
        old_value=old_value or "",
        new_value=new_value or "",
        reason=reason,
        **_context_snapshot(actor),
        **owner,
        **extra,
    )
    # Tell the people this concerns (in-app, email, internal note). Never raises.
    from ismp.ticket_events import on_audit

    on_audit(kind, ticket, entry)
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
    from ismp.requester_email import notify_requester_status_change
    notify_requester_status_change(kind, ticket, entry)
    return entry

def _audit_text(value):
    """Turn a field value into the text stored in an audit entry."""
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "get_username"):
        return value.get_username()
    return str(value)


def record_ticket_created(kind, ticket, actor=None, reason=""):
    """Record who created a ticket. Anonymous public reports have no actor."""

    if kind == "incident":
        created_at = ticket.created_at
        number = ticket.ticket_number
        default_reason = f"Reported via the {ticket.source} form"
    else:
        created_at = ticket.createdAt
        number = ticket.ticketNumber
        default_reason = "Service request submitted"
    return record_audit(
        kind,
        ticket,
        actor if actor is not None else ticket.requester,
        TicketAuditEntry.ACTION_TICKET_CREATED,
        field="ticket",
        new_value=number,
        reason=reason or default_reason,
        created_at=created_at,
    )


def record_field_edits(kind, ticket, actor, previous, field_names, reason=""):
    """Record one entry per field whose value really changed."""

    entries = []
    for name in field_names:
        old_text = _audit_text(getattr(previous, name, None))
        new_text = _audit_text(getattr(ticket, name, None))
        if old_text == new_text:
            continue
        entries.append(
            record_audit(
                kind,
                ticket,
                actor,
                TicketAuditEntry.ACTION_FIELD_EDITED,
                field=name,
                old_value=old_text,
                new_value=new_text,
                reason=reason,
            )
        )
    return entries