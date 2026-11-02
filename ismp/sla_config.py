"""Reads the SLA configuration from the database.

``load_calendar`` turns the configured week, breaks, holidays and time zone
into the ``WorkingCalendar`` that ``ismp.sla_calendar`` works with.
``target_minutes_for`` picks a ticket's target: the category's own target if
it has one, otherwise the default for the priority.
"""

from zoneinfo import ZoneInfo

from ismp.models import (
    SLATarget,
    SlaConfiguration,
    SlaDefaultTarget,
    SlaHoliday,
    SlaWorkingDay,
)
from ismp.sla_calendar import WorkingCalendar


def day_windows(start, end, breaks):
    """The working stretches of one day: its hours minus its breaks."""
    windows = []
    cursor = start
    for break_start, break_end in sorted(breaks):
        if break_start > cursor:
            windows.append((cursor, min(break_start, end)))
        cursor = max(cursor, break_end)
    if cursor < end:
        windows.append((cursor, end))
    return tuple(windows)


def load_calendar():
    config = SlaConfiguration.load()
    week = {}
    for day in SlaWorkingDay.objects.prefetch_related("breaks"):
        if day.is_working_day and day.start_time and day.end_time:
            breaks = [(b.start_time, b.end_time) for b in day.breaks.all()]
            week[day.weekday] = day_windows(
                day.start_time, day.end_time, breaks
            )
        else:
            week[day.weekday] = ()
    holidays = frozenset(SlaHoliday.objects.values_list("date", flat=True))
    return WorkingCalendar(
        tz=ZoneInfo(config.time_zone), week=week, holidays=holidays
    )


def target_minutes_for(category_id, priority):
    """A category's own target wins; otherwise the priority's default."""
    own = (
        SLATarget.objects.filter(
            category_id=category_id, priority=priority, is_active=True
        )
        .values_list("target_minutes", flat=True)
        .first()
    )
    if own is not None:
        return own
    return (
        SlaDefaultTarget.objects.filter(priority=priority)
        .values_list("target_minutes", flat=True)
        .first()
    )