"""Display states for tickets.

Maps the raw ticket status values onto the four states people see: Open,
In Progress, Resolved and Closed. The stored status is unchanged and is still
what the API saves and filters on.
"""

OPEN = "OPEN"
IN_PROGRESS = "IN_PROGRESS"
RESOLVED = "RESOLVED"
CLOSED = "CLOSED"

STATE_LABELS = {
    OPEN: "Open",
    IN_PROGRESS: "In Progress",
    RESOLVED: "Resolved",
    CLOSED: "Closed",
}
STATE_ORDER = (OPEN, IN_PROGRESS, RESOLVED, CLOSED)

STATUS_TO_STATE = {
    "SUBMITTED": OPEN,
    "PENDING_APPROVAL": OPEN,
    "OPEN": OPEN,
    "REOPENED": OPEN,
    "IN_PROGRESS": IN_PROGRESS,
    "PENDING": IN_PROGRESS,
    "PENDING_PARTS": IN_PROGRESS,
    "RESOLVED": RESOLVED,
    "CLOSED": CLOSED,
}


def get_state(status):
    """Return the display state for a raw status, or None if unknown."""

    return STATUS_TO_STATE.get(status)


def get_state_label(status):
    state = get_state(status)
    return STATE_LABELS[state] if state else ""


def is_closed(ticket) -> bool:
    """Whether the ticket is closed, whichever path closed it."""

    return get_state(ticket.status) == CLOSED


def is_awaiting_confirmation(ticket) -> bool:
    """Whether the ticket is resolved and still waiting for the requester."""

    return get_state(ticket.status) == RESOLVED


def closure_flags(ticket) -> dict:
    """The two closure answers every payload reports, decided once here."""

    return {
        "closed": is_closed(ticket),
        "awaiting_confirmation": is_awaiting_confirmation(ticket),
    }


def statuses_for_states(states):
    """Return the raw statuses that belong to the given display states."""

    return {
        status
        for status, state in STATUS_TO_STATE.items()
        if state in states
    }