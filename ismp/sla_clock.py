"""SLA clock rules for incidents.

Each function returns a dict of field values to save; none of them writes to
the database, so the callers (submission, priority change, status change)
decide how to save them, including with F() expressions where they need to.

* start_clock  :          a fresh clock from ``now`` (submission, reopen)
* change_priority_clock:  a fresh clock with the new priority's target;
                       if the ticket is paused, the target is stored and the
                       clock stays paused until resume
* pause_clock          freeze the working time left
* resume_clock         restart the clock with the working time left

Targets and the calendar come from ``ismp.sla_config``.
"""

from datetime import timedelta

from ismp.sla_calendar import add_working_time, working_time_between
from ismp.sla_config import load_calendar, target_minutes_for

# Statuses in which an incident's clock is paused.
PAUSING_STATUSES = frozenset({"PENDING", "PENDING_PARTS"})
# Statuses in which the clock has stopped for good.
STOPPING_STATUSES = frozenset({"RESOLVED", "CLOSED"})

NO_CLOCK = {
    "sla_target_minutes": None,
    "sla_clock_started_at": None,
    "sla_due_at": None,
    "sla_paused_at": None,
    "sla_remaining_seconds": None,
}


def start_clock(category_id, priority, now, calendar=None):
    """A fresh running clock from ``now``, or no clock if there is no target."""
    target = target_minutes_for(category_id, priority)
    if target is None:
        return dict(NO_CLOCK)
    calendar = calendar or load_calendar()
    return {
        "sla_target_minutes": target,
        "sla_clock_started_at": now,
        "sla_due_at": add_working_time(
            now, timedelta(minutes=target), calendar
        ),
        "sla_paused_at": None,
        "sla_remaining_seconds": None,
    }


def pause_clock(incident, now, calendar=None):
    """Freeze the working time left. Nothing to do if already paused."""
    if incident.sla_due_at is None or incident.sla_paused_at is not None:
        return {}
    calendar = calendar or load_calendar()
    left = working_time_between(now, incident.sla_due_at, calendar)
    return {
        "sla_paused_at": now,
        "sla_remaining_seconds": int(left.total_seconds()),
    }


def resume_clock(incident, now, calendar=None):
    """Restart the clock with the working time that was left."""
    if incident.sla_paused_at is None:
        return {}
    calendar = calendar or load_calendar()
    left = timedelta(seconds=incident.sla_remaining_seconds or 0)
    return {
        "sla_due_at": add_working_time(now, left, calendar),
        "sla_paused_at": None,
        "sla_remaining_seconds": None,
    }


def change_priority_clock(incident, new_priority, now, calendar=None):
    """A new clock from ``now`` with the new priority's target.

    While the ticket is paused the new budget is stored and the clock stays
    paused; resume_clock starts it.
    """
    if incident.sla_paused_at is None:
        return start_clock(incident.category_id, new_priority, now, calendar)

    target = target_minutes_for(incident.category_id, new_priority)
    if target is None:
        return dict(NO_CLOCK)
    return {
        "sla_target_minutes": target,
        "sla_clock_started_at": now,
        "sla_remaining_seconds": target * 60,
    }