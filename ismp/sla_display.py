"""SLA display fields for ticket rows and ticket detail.

``sla_display_fields`` turns an incident's stored clock into the values the
screen shows. It reads the incident and a ``WorkingCalendar`` and never
touches the database, so callers load the calendar once per page and pass
it to every row.

* sla_target_minutes     the working-time budget, or None for old tickets
* sla_remaining_minutes  working minutes left; negative once overdue;
                         frozen while paused
* sla_percent_elapsed    0 and up, one decimal; above 100 when overdue
* sla_clock              "running", "paused", "stopped" or None (no SLA)
* sla_paused             True while the clock is paused
"""

from ismp.sla_calendar import working_time_between
from ismp.sla_clock import STOPPING_STATUSES

NO_SLA_FIELDS = {
    "sla_target_minutes": None,
    "sla_remaining_minutes": None,
    "sla_percent_elapsed": None,
    "sla_clock": None,
    "sla_paused": False,
}


def _signed_working_minutes(start, end, calendar):
    """Working minutes from start to end; negative when end is earlier."""
    if end >= start:
        return working_time_between(start, end, calendar).total_seconds() / 60
    return -working_time_between(end, start, calendar).total_seconds() / 60


def sla_display_fields(incident, now, calendar):
    due = incident.sla_due_at
    if due is None:
        return dict(NO_SLA_FIELDS)

    target = incident.sla_target_minutes
    paused = incident.sla_paused_at is not None

    if incident.status in STOPPING_STATUSES:
        clock = "stopped"
        reference = incident.resolved_at or now
        remaining = _signed_working_minutes(reference, due, calendar)
    elif paused:
        clock = "paused"
        remaining = (incident.sla_remaining_seconds or 0) / 60
    else:
        clock = "running"
        remaining = _signed_working_minutes(now, due, calendar)

    percent = None
    if target:
        percent = round(max(0.0, (target - remaining) * 100 / target), 1)

    return {
        "sla_target_minutes": target,
        "sla_remaining_minutes": round(remaining),
        "sla_percent_elapsed": percent,
        "sla_clock": clock,
        "sla_paused": paused,
    }
def requester_sla_fields(ticket):
    """The only SLA values a requester may see: when to expect resolution.

    The date is hidden while the ticket is on hold (the stored deadline is
    stale then) and once it is resolved or closed.
    """
    active = ticket.status not in STOPPING_STATUSES
    paused = active and ticket.sla_paused_at is not None
    return {
        "sla_due_at": ticket.sla_due_at if active and not paused else None,
        "sla_paused": paused,
    }