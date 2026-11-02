"""Working-time arithmetic for SLA clocks.

Pure functions over a ``WorkingCalendar``: no database and no Django models,
so they can be tested on their own. Time outside working hours, on
non-working weekdays and on school holidays never counts.

All moments must be timezone-aware. Working windows are built in the
calendar's own time zone, so a moment given in UTC is converted correctly.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo

# How far ahead to look for working time before giving up. Guards against a
# calendar whose every day is a holiday.
MAX_SEARCH_DAYS = 3660

NO_WORKING_TIME = "The working calendar has no working time."


@dataclass(frozen=True)
class WorkingCalendar:
    """When the clock runs.

    ``week`` maps a weekday (Monday is 0) to a tuple of ``(start, end)``
    local times, in order and not overlapping. A weekday that is missing, or
    mapped to an empty tuple, is not a working day. ``holidays`` are local
    dates on which the clock does not run at all.
    """

    tz: tzinfo
    week: dict
    holidays: frozenset = frozenset()

    def windows_on(self, day: date):
        """The working windows of one local day, as aware datetimes."""
        if day in self.holidays:
            return []
        return [
            (
                datetime.combine(day, start, tzinfo=self.tz),
                datetime.combine(day, end, tzinfo=self.tz),
            )
            for start, end in self.week.get(day.weekday(), ())
        ]

    @property
    def has_working_time(self):
        return any(self.week.get(weekday) for weekday in range(7))


def _require_aware(moment):
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("Moments must be timezone-aware.")


def _local_day(moment, calendar):
    return moment.astimezone(calendar.tz).date()


def is_working_time(moment, calendar):
    """True when the clock is running at ``moment``."""
    _require_aware(moment)
    day = _local_day(moment, calendar)
    return any(start <= moment < end for start, end in calendar.windows_on(day))


def next_working_start(moment, calendar):
    """The first instant at or after ``moment`` when the clock runs."""
    _require_aware(moment)
    if not calendar.has_working_time:
        raise ValueError(NO_WORKING_TIME)

    day = _local_day(moment, calendar)
    for _ in range(MAX_SEARCH_DAYS):
        for start, end in calendar.windows_on(day):
            if end <= moment:
                continue
            return max(start, moment)
        day += timedelta(days=1)
    raise ValueError(NO_WORKING_TIME)


def add_working_time(start, duration, calendar):
    """The moment at which ``duration`` of working time has passed.

    Counting begins at ``start`` if the clock is running then, otherwise at
    the next opening. A duration that exactly fills a window ends at the end
    of that window. A zero or negative duration returns ``start`` unchanged.
    """
    _require_aware(start)
    if duration <= timedelta(0):
        return start
    if not calendar.has_working_time:
        raise ValueError(NO_WORKING_TIME)

    remaining = duration
    day = _local_day(start, calendar)
    for _ in range(MAX_SEARCH_DAYS):
        for window_start, window_end in calendar.windows_on(day):
            if window_end <= start:
                continue
            begin = max(window_start, start)
            available = window_end - begin
            if available >= remaining:
                return begin + remaining
            remaining -= available
        day += timedelta(days=1)
    raise ValueError(NO_WORKING_TIME)


def working_time_between(start, end, calendar):
    """The working time that passed between ``start`` and ``end``."""
    _require_aware(start)
    _require_aware(end)
    if end <= start:
        return timedelta(0)

    total = timedelta(0)
    day = _local_day(start, calendar)
    last_day = _local_day(end, calendar)
    while day <= last_day:
        for window_start, window_end in calendar.windows_on(day):
            low = max(window_start, start)
            high = min(window_end, end)
            if high > low:
                total += high - low
        day += timedelta(days=1)
    return total