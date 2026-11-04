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
    "sla_paused_seconds": 0,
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
        "sla_paused_seconds": 0,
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

def _paused_total(incident, now):
    """Wall-clock seconds paused so far, including the pause now ending."""
    spent = max(0, int((now - incident.sla_paused_at).total_seconds()))
    return (incident.sla_paused_seconds or 0) + spent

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
        "sla_paused_seconds": _paused_total(incident, now),
    }


def change_priority_clock(
    incident, new_priority, now, calendar=None, category_id=None
):
    """A new clock from ``now`` with the new priority's target.

    ``category_id`` is for a transfer that also changes the category; it
    defaults to the incident's current one. While the ticket is paused the
    new budget is stored and the clock stays paused; resume_clock starts it.
    """
    category_id = category_id or incident.category_id
    if incident.sla_paused_at is None:
        return start_clock(category_id, new_priority, now, calendar)

    target = target_minutes_for(category_id, new_priority)
    if target is None:
        return dict(NO_CLOCK)
    return {
        "sla_target_minutes": target,
        "sla_clock_started_at": now,
        "sla_remaining_seconds": target * 60,
    }

def transition_clock(incident, old_status, new_status, now, calendar=None):
    """Clock changes for an incident moving from one status to another.

    * leaving Resolved for an active status is a reopen: a fresh clock
    * entering Resolved or Closed stops the clock; if it was paused, the
      deadline is rebuilt from the time left, so compliance compares the
      resolution with the right deadline
    * entering Pending or Pending Parts pauses; leaving them resumes
    """
    if old_status == "RESOLVED" and new_status not in STOPPING_STATUSES:
        clock = start_clock(
            incident.category_id, incident.priority, now, calendar
        )
        if new_status in PAUSING_STATUSES and clock["sla_due_at"] is not None:
            clock["sla_paused_at"] = now
            clock["sla_remaining_seconds"] = clock["sla_target_minutes"] * 60
        return clock

    if new_status in STOPPING_STATUSES:
        if old_status in STOPPING_STATUSES or incident.sla_paused_at is None:
            return {}
        changes = {"sla_paused_at": None, "sla_remaining_seconds": None}
        if incident.sla_remaining_seconds:
            calendar = calendar or load_calendar()
            changes["sla_due_at"] = add_working_time(
                now,
                timedelta(seconds=incident.sla_remaining_seconds),
                calendar,
            )
        return changes

    if new_status in PAUSING_STATUSES and old_status not in PAUSING_STATUSES:
        return pause_clock(incident, now, calendar)

    if old_status in PAUSING_STATUSES and new_status not in PAUSING_STATUSES:
        return resume_clock(incident, now, calendar)

    return {}