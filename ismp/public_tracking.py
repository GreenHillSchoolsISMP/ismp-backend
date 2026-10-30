"""Public-safe pieces of the tracking response.

Everything here is built from a whitelist: only fixed wording written by the
app and dates leave this module. Free text from staff (audit `reason`,
`old_value`, work notes) and internal actions never appear.
"""

from ismp.models import Incident, TicketAuditEntry

STATUS_LABELS = dict(Incident.STATUS_CHOICES)

ASSIGNED_LABEL = "Assigned to a technician"
PUBLIC_ACTION_LABELS = {
    TicketAuditEntry.ACTION_SELF_ASSIGNED: ASSIGNED_LABEL,
    TicketAuditEntry.ACTION_REASSIGNED: ASSIGNED_LABEL,
    TicketAuditEntry.ACTION_ACCEPTED: "Accepted by the technician",
}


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
    """Who is handling the ticket: first name and team, or None."""
    first_name = _first_name(incident.assigned_to)
    if first_name is None:
        return None
    department = incident.department
    return {
        "first_name": first_name,
        "team": department.name if department else None,
    }


def public_updates(incident):
    """A timeline of progress, oldest first, with fixed wording only."""
    events = [("Received", incident.created_at)]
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
        events.append((label, entry.created_at))

    if incident.resolved_at and not has_resolved_entry:
        events.append(("Resolved", incident.resolved_at))

    events.sort(key=lambda event: event[1])

    updates = []
    for label, at in events:
        # Several reassignments in a row read as one "assigned" step.
        if updates and updates[-1]["label"] == label:
            continue
        updates.append({"label": label, "at": at})
    return updates


def public_progress(incident):
    return {
        "stage_dates": {
            "received_at": incident.created_at,
            "accepted_at": incident.accepted_at,
            "resolved_at": incident.resolved_at,
        },
        "handler": public_handler(incident),
        "updates": public_updates(incident),
    }