"""Rebuild the SLA clock of an open incident from its audit history.

``backfill_clock`` is pure: it takes the incident, its audit entries, the
target and a calendar, and returns the clock fields to save. Status values
in the audit log may be codes ("PENDING_PARTS") or labels ("Pending Parts");
both are understood.

* The clock starts at creation, or at the latest priority change or reopen.
* Earlier hold periods are measured in working time and added to the budget.
* A ticket that is on hold now is stored paused with its remaining time.
"""

from datetime import timedelta

from ismp.sla_calendar import add_working_time, working_time_between
from ismp.sla_clock import PAUSING_STATUSES, STOPPING_STATUSES

ACTION_PRIORITY = "PRIORITY_CHANGED"
ACTION_STATUS = "STATUS_CHANGED"


def _code(value):
    return (value or "").strip().upper().replace(" ", "_")


def backfill_clock(incident, entries, target_minutes, calendar):
    ordered = sorted(entries, key=lambda entry: entry.created_at)

    started = incident.created_at
    for entry in ordered:
        if entry.action == ACTION_PRIORITY:
            started = max(started, entry.created_at)
        elif (
            entry.action == ACTION_STATUS
            and _code(entry.old_value) == "RESOLVED"
            and _code(entry.new_value) not in STOPPING_STATUSES
        ):
            started = max(started, entry.created_at)

    budget = timedelta(minutes=target_minutes)
    paused_work = timedelta(0)
    paused_wall = 0
    pause_start = None
    for entry in ordered:
        if entry.action != ACTION_STATUS or entry.created_at < started:
            continue
        pausing = _code(entry.new_value) in PAUSING_STATUSES
        if pausing and pause_start is None:
            pause_start = entry.created_at
        elif not pausing and pause_start is not None:
            paused_work += working_time_between(
                pause_start, entry.created_at, calendar
            )
            paused_wall += int(
                (entry.created_at - pause_start).total_seconds()
            )
            pause_start = None

    values = {
        "sla_target_minutes": target_minutes,
        "sla_clock_started_at": started,
        "sla_paused_seconds": paused_wall,
    }

    if incident.status in PAUSING_STATUSES:
        if pause_start is None:
            paused_before_start = any(
                entry.action == ACTION_STATUS
                and _code(entry.new_value) in PAUSING_STATUSES
                for entry in ordered
            )
            pause_start = (
                started
                if paused_before_start
                else max(started, incident.updated_at)
            )
        used = working_time_between(started, pause_start, calendar)
        used = max(timedelta(0), used - paused_work)
        remaining = max(timedelta(0), budget - used)
        values.update(
            sla_paused_at=pause_start,
            sla_remaining_seconds=int(remaining.total_seconds()),
        )
        return values

    values.update(
        sla_due_at=add_working_time(started, budget + paused_work, calendar),
        sla_paused_at=None,
        sla_remaining_seconds=None,
    )
    return values