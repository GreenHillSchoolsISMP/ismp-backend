"""Public-safe pieces of the tracking response.

Progress and updates reuse the same builders as the signed-in screens, so the
frontend reads one format. This module adds only the handler and a shortened
title, both built so that nothing staff typed leaves it.
"""

from ismp.models import Incident, TicketAuditEntry
from ismp.ticket_closure_info import ACTION_REQUESTER_REOPENED

STATUS_LABELS = dict(Incident.STATUS_CHOICES)

ASSIGNED_LABEL = "Assigned to a technician"
PUBLIC_ACTION_LABELS = {
    TicketAuditEntry.ACTION_SELF_ASSIGNED: ASSIGNED_LABEL,
    TicketAuditEntry.ACTION_REASSIGNED: ASSIGNED_LABEL,
    TicketAuditEntry.ACTION_ACCEPTED: "Accepted by the technician",
    ACTION_REQUESTER_REOPENED: "Reopened by the requester",
}
from ismp.ticket_progress_tracker import get_tracker_progress
from ismp.ticket_updates import _timeline

TITLE_LIMIT = 40


def _first_name(user):
    """First word of the profile's full name, or None.

    Never falls back to the username, which can be an email or an ID.
    """
    if user is None:
        return None
    profile = getattr(user, "profile", None)
    full_name = (profile.full_name if profile is not None else "").strip()
    if not full_name or "@" in full_name:
        return None
    return full_name.split()[0]


def public_handler(incident):
    """Who is handling the ticket: first name and department, or None."""
    first_name = _first_name(incident.assigned_to)
    if first_name is None:
        return None
    department = incident.department
    return {
        "first_name": first_name,
        "role": department.name if department else None,
    }


def public_updates(incident):
    """A timeline of progress, oldest first, with fixed wording only."""
    events = [("Received", incident.created_at, None)]
    has_resolved_entry = False

    for entry in incident.audit_entries.all():
        if entry.action == TicketAuditEntry.ACTION_STATUS_CHANGED:
            label = STATUS_LABELS.get(entry.new_value)
            if label is None:
                continue  # free text, not a real status: never shown
            if entry.new_value == "RESOLVED":
                has_resolved_entry = True
        else:
            label = PUBLIC_ACTION_LABELS.get(entry.action)
            if label is None:
                continue  # priority changes, SLA escalations, future actions
        note = (
            f"Reason: {entry.reason.strip()}"
            if entry.action == ACTION_REQUESTER_REOPENED
            and entry.reason.strip()
            else None
        )
        events.append((label, entry.created_at, note))

    if incident.resolved_at and not has_resolved_entry:
        events.append(("Resolved", incident.resolved_at, None))

    events.sort(key=lambda event: event[1])

    updates = []
    for label, at, note in events:
        # Several reassignments in a row read as one "assigned" step.
        if updates and updates[-1]["label"] == label:
            continue
        update = {"label": label, "at": at}
        if note is not None:
            update["note"] = note
        updates.append(update)
    return updates

STAGE_KEYS = {
    "OPEN": "open",
    "IN_PROGRESS": "in_progress",
    "PENDING": "pending",
    "PENDING_PARTS": "pending_parts",
    "RESOLVED": "resolved",
    "CLOSED": "closed",
}


def public_stage_dates(incident):
    """When each stage was first reached, or None if it never was."""
    dates = {key: None for key in STAGE_KEYS.values()}
    dates["open"] = incident.created_at

    for entry in incident.audit_entries.all():
        if entry.action != TicketAuditEntry.ACTION_STATUS_CHANGED:
            continue
        key = STAGE_KEYS.get(entry.new_value)
        if key and dates[key] is None:
            dates[key] = entry.created_at

    if dates["resolved"] is None and incident.resolved_at:
        dates["resolved"] = incident.resolved_at
    if dates["closed"] is None and incident.closed_at:
        dates["closed"] = incident.closed_at
    return dates

TITLE_LIMIT = 40


def public_title(incident):
    """The title, cut to 40 characters so long free text stays out."""
    title = (incident.title or "").strip()
    if len(title) <= TITLE_LIMIT:
        return title
    return title[:TITLE_LIMIT].rstrip() + "…"


def _public_timeline(incident):
    updates = _timeline("incident", incident)
    reopen_events = {}
    for event in public_updates(incident):
        if event["label"] == "Reopened by the requester":
            reopen_events.setdefault(event["at"], []).append(event)
    for update in updates:
        if update["label"] != "Ticket reopened":
            continue
        events_at_time = reopen_events.get(update["at"])
        if events_at_time:
            public_event = events_at_time.pop()
            update["label"] = public_event["label"]
            if "note" in public_event:
                update["note"] = public_event["note"]
            else:
                update.pop("note", None)
    return updates


def public_progress(incident):
    return {
        **get_tracker_progress("incident", incident),
        "handler": public_handler(incident),
        "updates": _public_timeline(incident),
    }