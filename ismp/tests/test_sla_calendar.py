from datetime import date, datetime, time, timedelta
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from ismp.sla_calendar import (
    WorkingCalendar,
    add_working_time,
    is_working_time,
    next_working_start,
    working_time_between,
)

KAMPALA = ZoneInfo("Africa/Kampala")
OFFICE_DAY = ((time(8, 0), time(17, 0)),)
WEEKDAYS = {day: OFFICE_DAY for day in range(5)}  # Monday to Friday


def calendar(holidays=(), week=None):
    return WorkingCalendar(
        tz=KAMPALA,
        week=WEEKDAYS if week is None else week,
        holidays=frozenset(holidays),
    )


def at(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=KAMPALA)


def hours(count):
    return timedelta(hours=count)


# 2 Nov 2026 is a Monday, 6 Nov a Friday, 7 Nov a Saturday.


class AddWorkingTimeTests(SimpleTestCase):
    def test_inside_one_working_day(self):
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 10), hours(2), calendar()),
            at(2026, 11, 2, 12),
        )

    def test_runs_into_the_next_working_day(self):
        # 1h left on Monday (16:00-17:00), then 2h on Tuesday morning.
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 16), hours(3), calendar()),
            at(2026, 11, 3, 10),
        )

    def test_skips_the_weekend(self):
        self.assertEqual(
            add_working_time(at(2026, 11, 6, 16), hours(2), calendar()),
            at(2026, 11, 9, 9),
        )

    def test_submitted_before_opening_starts_at_opening(self):
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 7), hours(1), calendar()),
            at(2026, 11, 2, 9),
        )

    def test_submitted_after_closing_starts_next_morning(self):
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 18), hours(1), calendar()),
            at(2026, 11, 3, 9),
        )

    def test_submitted_on_a_weekend_starts_on_monday(self):
        self.assertEqual(
            add_working_time(at(2026, 11, 7, 12), hours(1), calendar()),
            at(2026, 11, 9, 9),
        )

    def test_exactly_filling_the_day_ends_at_closing_time(self):
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 8), hours(9), calendar()),
            at(2026, 11, 2, 17),
        )

    def test_starting_at_closing_time_counts_from_the_next_day(self):
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 17), hours(1), calendar()),
            at(2026, 11, 3, 9),
        )

    def test_zero_or_negative_duration_returns_the_start(self):
        start = at(2026, 11, 7, 12)
        self.assertEqual(add_working_time(start, timedelta(0), calendar()), start)
        self.assertEqual(add_working_time(start, hours(-1), calendar()), start)

    def test_a_holiday_on_the_way_is_skipped(self):
        # Friday 25 Dec 2026 is a holiday: 1h Thursday, then Monday 28 Dec.
        holidays = [date(2026, 12, 25)]
        self.assertEqual(
            add_working_time(at(2026, 12, 24, 16), hours(2), calendar(holidays)),
            at(2026, 12, 28, 9),
        )

    def test_a_holiday_in_the_middle_of_the_week(self):
        # Wednesday 4 Nov is a holiday: 1h Tuesday, then Thursday morning.
        holidays = [date(2026, 11, 4)]
        self.assertEqual(
            add_working_time(at(2026, 11, 3, 16), hours(2), calendar(holidays)),
            at(2026, 11, 5, 9),
        )

    def test_a_ticket_submitted_on_a_holiday_starts_after_it(self):
        holidays = [date(2026, 11, 4)]
        self.assertEqual(
            add_working_time(at(2026, 11, 4, 10), hours(1), calendar(holidays)),
            at(2026, 11, 5, 9),
        )

    def test_default_priority_targets_in_working_time(self):
        # Critical, 4h, submitted Monday 15:00: 2h Monday + 2h Tuesday.
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 15), hours(4), calendar()),
            at(2026, 11, 3, 10),
        )
        # Low, 72h, is exactly eight 9-hour days: Monday 2 Nov to Wed 11 Nov.
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 8), hours(72), calendar()),
            at(2026, 11, 11, 17),
        )

    def test_a_moment_given_in_utc_is_converted(self):
        # 07:00 UTC is 10:00 in Kampala (UTC+3).
        start = datetime(2026, 11, 2, 7, 0, tzinfo=dt_timezone.utc)
        self.assertEqual(
            add_working_time(start, hours(2), calendar()), at(2026, 11, 2, 12)
        )

    def test_a_lunch_break_is_not_counted(self):
        week = {day: ((time(8), time(12)), (time(13), time(17))) for day in range(5)}
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 11), hours(2), calendar(week=week)),
            at(2026, 11, 2, 14),
        )

    def test_a_calendar_with_no_working_time_is_refused(self):
        with self.assertRaises(ValueError):
            add_working_time(at(2026, 11, 2, 10), hours(1), calendar(week={}))

    def test_a_calendar_where_every_day_is_a_holiday_is_refused(self):
        everyday = [date(2026, 11, 1) + timedelta(days=n) for n in range(4000)]
        with self.assertRaises(ValueError):
            add_working_time(at(2026, 11, 2, 10), hours(1), calendar(everyday))

    def test_naive_moments_are_refused(self):
        with self.assertRaises(ValueError):
            add_working_time(datetime(2026, 11, 2, 10), hours(1), calendar())


class WorkingTimeBetweenTests(SimpleTestCase):
    def test_inside_one_day(self):
        self.assertEqual(
            working_time_between(at(2026, 11, 2, 10), at(2026, 11, 2, 12), calendar()),
            hours(2),
        )

    def test_across_a_weekend(self):
        self.assertEqual(
            working_time_between(at(2026, 11, 6, 16), at(2026, 11, 9, 9), calendar()),
            hours(2),
        )

    def test_a_whole_weekend_is_nothing(self):
        self.assertEqual(
            working_time_between(at(2026, 11, 7, 0), at(2026, 11, 8, 23), calendar()),
            timedelta(0),
        )

    def test_starting_outside_working_hours(self):
        self.assertEqual(
            working_time_between(at(2026, 11, 7, 12), at(2026, 11, 9, 9), calendar()),
            hours(1),
        )

    def test_a_holiday_is_not_counted(self):
        holidays = [date(2026, 11, 4)]
        self.assertEqual(
            working_time_between(
                at(2026, 11, 3, 16), at(2026, 11, 5, 9), calendar(holidays)
            ),
            hours(2),
        )

    def test_end_before_start_is_nothing(self):
        self.assertEqual(
            working_time_between(at(2026, 11, 2, 12), at(2026, 11, 2, 10), calendar()),
            timedelta(0),
        )

    def test_adding_then_measuring_gives_back_the_duration(self):
        cal = calendar([date(2026, 11, 4), date(2026, 11, 12)])
        starts = [
            at(2026, 11, 2, 7, 30),
            at(2026, 11, 2, 12),
            at(2026, 11, 6, 16, 30),
            at(2026, 11, 7, 10),
            at(2026, 11, 4, 9),
        ]
        durations = [timedelta(minutes=30), hours(5), hours(20), hours(100)]
        for start in starts:
            for duration in durations:
                end = add_working_time(start, duration, cal)
                self.assertEqual(
                    working_time_between(start, end, cal), duration, (start, duration)
                )


class WorkingTimeChecksTests(SimpleTestCase):
    def test_is_working_time(self):
        cal = calendar([date(2026, 11, 4)])
        self.assertTrue(is_working_time(at(2026, 11, 2, 8), cal))
        self.assertTrue(is_working_time(at(2026, 11, 2, 16, 59), cal))
        self.assertFalse(is_working_time(at(2026, 11, 2, 17), cal))
        self.assertFalse(is_working_time(at(2026, 11, 2, 7, 59), cal))
        self.assertFalse(is_working_time(at(2026, 11, 7, 10), cal))
        self.assertFalse(is_working_time(at(2026, 11, 4, 10), cal))

    def test_next_working_start(self):
        cal = calendar([date(2026, 11, 9)])
        self.assertEqual(
            next_working_start(at(2026, 11, 2, 10), cal), at(2026, 11, 2, 10)
        )
        self.assertEqual(
            next_working_start(at(2026, 11, 2, 6), cal), at(2026, 11, 2, 8)
        )
        self.assertEqual(
            next_working_start(at(2026, 11, 2, 18), cal), at(2026, 11, 3, 8)
        )
        # Friday evening: the weekend, then Monday 9 Nov is a holiday.
        self.assertEqual(
            next_working_start(at(2026, 11, 6, 18), cal), at(2026, 11, 10, 8)
        )