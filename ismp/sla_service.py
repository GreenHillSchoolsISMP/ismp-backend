"""SLA clock rules for service requests.

Service requests are measured by urgency, using the same four default
targets as incidents (no per-category targets). Each function adapts the
ticket to the incident clock in ``ismp.sla_clock`` and returns the field
values to save; none of them writes to the database.
"""

from types import SimpleNamespace

from ismp.sla_clock import change_priority_clock, start_clock, transition_clock

URGENCY_TO_PRIORITY = {
    "CRITICAL": "P1",
    "HIGH": "P2",
    "MEDIUM": "P3",
    "LOW": "P4",
}


def priority_for_urgency(urgency):
    return URGENCY_TO_PRIORITY.get(urgency)


def _subject(ticket):
    return SimpleNamespace(
        category_id=None,
        priority=priority_for_urgency(ticket.urgency),
        sla_due_at=ticket.sla_due_at,
        sla_paused_at=ticket.sla_paused_at,
        sla_remaining_seconds=ticket.sla_remaining_seconds,
        sla_paused_seconds=ticket.sla_paused_seconds,
    )


def start_service_clock(urgency, now, calendar=None):
    """A fresh running clock from ``now``, or no clock for unknown urgency."""
    return start_clock(None, priority_for_urgency(urgency), now, calendar)


def change_urgency_clock(ticket, new_urgency, now, calendar=None):
    """A new clock from ``now`` with the new urgency's target."""
    return change_priority_clock(
        _subject(ticket), priority_for_urgency(new_urgency), now, calendar
    )


def transition_service_clock(ticket, old_status, new_status, now, calendar=None):
    """Pause on Pending Parts, resume afterwards, stop on Resolved."""
    return transition_clock(
        _subject(ticket), old_status, new_status, now, calendar
    )