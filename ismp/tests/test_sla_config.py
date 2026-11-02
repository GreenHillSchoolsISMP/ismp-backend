from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from ismp.models import (
    Category,
    SLATarget,
    SlaBreak,
    SlaConfiguration,
    SlaDefaultTarget,
    SlaHoliday,
    SlaWorkingDay,
)
from ismp.sla_calendar import add_working_time
from ismp.sla_config import day_windows, load_calendar, target_minutes_for

KAMPALA = ZoneInfo("Africa/Kampala")


def at(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=KAMPALA)


# 2 Nov 2026 is a Monday.


class DayWindowsTests(SimpleTestCase):
    def test_a_day_without_breaks_is_one_window(self):
        self.assertEqual(
            day_windows(time(8), time(17), []), ((time(8), time(17)),)
        )

    def test_breaks_split_the_day(self):
        breaks = [
            (time(13), time(14)),
            (time(10), time(10, 30)),
        ]
        self.assertEqual(
            day_windows(time(8), time(17), breaks),
            (
                (time(8), time(10)),
                (time(10, 30), time(13)),
                (time(14), time(17)),
            ),
        )

    def test_a_break_at_the_start_or_the_end(self):
        self.assertEqual(
            day_windows(time(8), time(17), [(time(8), time(9))]),
            ((time(9), time(17)),),
        )
        self.assertEqual(
            day_windows(time(8), time(17), [(time(16), time(17))]),
            ((time(8), time(16)),),
        )


class SeededConfigurationTests(TestCase):
    def test_default_targets_are_loaded(self):
        targets = dict(
            SlaDefaultTarget.objects.values_list("priority", "target_minutes")
        )
        self.assertEqual(
            targets, {"P1": 240, "P2": 480, "P3": 1440, "P4": 4320}
        )

    def test_time_zone_is_kampala(self):
        self.assertEqual(SlaConfiguration.load().time_zone, "Africa/Kampala")

    def test_the_school_week_is_loaded(self):
        days = {d.weekday: d for d in SlaWorkingDay.objects.all()}
        self.assertEqual(sorted(days), [0, 1, 2, 3, 4, 5, 6])
        for weekday in range(5):
            day = days[weekday]
            self.assertTrue(day.is_working_day)
            self.assertEqual((day.start_time, day.end_time), (time(8), time(17)))
            self.assertEqual(
                [(b.start_time, b.end_time) for b in day.breaks.all()],
                [(time(10), time(10, 30)), (time(13), time(14))],
            )
        for weekday in (5, 6):
            self.assertFalse(days[weekday].is_working_day)

    def test_the_default_targets_in_the_seeded_calendar(self):
        calendar = load_calendar()
        monday = at(2026, 11, 2, 8)
        # Critical 4h: 2h to 10:00, then 2h from 10:30.
        self.assertEqual(
            add_working_time(monday, timedelta(hours=4), calendar),
            at(2026, 11, 2, 12, 30),
        )
        # High 8h: the 7.5h Monday, then 30 minutes on Tuesday.
        self.assertEqual(
            add_working_time(monday, timedelta(hours=8), calendar),
            at(2026, 11, 3, 8, 30),
        )
        # Medium 24h: three 7.5h days, then 1.5h on Thursday.
        self.assertEqual(
            add_working_time(monday, timedelta(hours=24), calendar),
            at(2026, 11, 5, 9, 30),
        )
        # Low 72h: nine 7.5h days, then 4.5h on the tenth.
        self.assertEqual(
            add_working_time(monday, timedelta(hours=72), calendar),
            at(2026, 11, 13, 13, 0),
        )

    def test_breaks_and_weekends_are_skipped(self):
        calendar = load_calendar()
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 9), timedelta(hours=2), calendar),
            at(2026, 11, 2, 11, 30),
        )
        self.assertEqual(
            add_working_time(at(2026, 11, 6, 16), timedelta(hours=2), calendar),
            at(2026, 11, 9, 9),
        )


class CalendarLoadingTests(TestCase):
    def setUp(self):
        SlaBreak.objects.all().delete()
        SlaWorkingDay.objects.all().delete()
        SlaHoliday.objects.all().delete()

    def test_holidays_and_time_zone_are_used(self):
        for weekday in range(5):
            SlaWorkingDay.objects.create(
                weekday=weekday,
                is_working_day=True,
                start_time=time(9),
                end_time=time(12),
            )
        SlaHoliday.objects.create(date=date(2026, 11, 3), name="Test holiday")
        calendar = load_calendar()

        self.assertEqual(calendar.tz, KAMPALA)
        self.assertEqual(calendar.holidays, frozenset([date(2026, 11, 3)]))
        # Monday 11:00 + 2h: 1h on Monday, Tuesday is a holiday, so Wednesday.
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 11), timedelta(hours=2), calendar),
            at(2026, 11, 4, 10),
        )

    def test_a_day_that_is_switched_off_has_no_working_time(self):
        SlaWorkingDay.objects.create(weekday=0, is_working_day=False)
        SlaWorkingDay.objects.create(
            weekday=1, is_working_day=True, start_time=time(9), end_time=time(12)
        )
        calendar = load_calendar()

        self.assertEqual(calendar.week[0], ())
        self.assertEqual(
            add_working_time(at(2026, 11, 2, 10), timedelta(hours=1), calendar),
            at(2026, 11, 3, 10),
        )

    def test_the_time_zone_setting_is_honoured(self):
        config = SlaConfiguration.load()
        config.time_zone = "UTC"
        config.save()

        self.assertEqual(str(load_calendar().tz), "UTC")


class TargetLookupTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.electrical = Category.objects.create(name="Electrical")
        cls.plumbing = Category.objects.create(name="Plumbing")

    def test_a_category_target_wins(self):
        SLATarget.objects.create(
            category=self.electrical, priority="P1", target_minutes=120
        )

        self.assertEqual(target_minutes_for(self.electrical.pk, "P1"), 120)

    def test_other_categories_get_the_default(self):
        SLATarget.objects.create(
            category=self.electrical, priority="P1", target_minutes=120
        )

        self.assertEqual(target_minutes_for(self.plumbing.pk, "P1"), 240)
        self.assertEqual(target_minutes_for(self.electrical.pk, "P2"), 480)

    def test_an_inactive_category_target_is_ignored(self):
        SLATarget.objects.create(
            category=self.electrical,
            priority="P1",
            target_minutes=120,
            is_active=False,
        )

        self.assertEqual(target_minutes_for(self.electrical.pk, "P1"), 240)

    def test_an_unknown_priority_has_no_target(self):
        self.assertIsNone(target_minutes_for(self.electrical.pk, "P9"))


class ConfigurationValidationTests(TestCase):
    def test_a_working_day_needs_times_in_order(self):
        day = SlaWorkingDay(weekday=0, is_working_day=True)
        with self.assertRaises(ValidationError):
            day.full_clean()

        day = SlaWorkingDay(
            weekday=0,
            is_working_day=True,
            start_time=time(17),
            end_time=time(8),
        )
        with self.assertRaises(ValidationError):
            day.full_clean()

    def test_a_day_off_needs_no_times(self):
        SlaWorkingDay.objects.filter(weekday=6).delete()
        SlaWorkingDay(weekday=6, is_working_day=False).full_clean()

    def test_a_break_must_be_inside_the_working_hours(self):
        monday = SlaWorkingDay.objects.get(weekday=0)
        outside = SlaBreak(
            working_day=monday, start_time=time(7), end_time=time(8, 30)
        )
        with self.assertRaises(ValidationError):
            outside.full_clean()

    def test_breaks_cannot_overlap(self):
        monday = SlaWorkingDay.objects.get(weekday=0)
        clash = SlaBreak(
            working_day=monday, start_time=time(13, 30), end_time=time(14, 30)
        )
        with self.assertRaises(ValidationError):
            clash.full_clean()

    def test_a_break_must_end_after_it_starts(self):
        monday = SlaWorkingDay.objects.get(weekday=0)
        backwards = SlaBreak(
            working_day=monday, start_time=time(15), end_time=time(14)
        )
        with self.assertRaises(ValidationError):
            backwards.full_clean()

    def test_a_valid_extra_break_is_accepted(self):
        monday = SlaWorkingDay.objects.get(weekday=0)
        SlaBreak(
            working_day=monday, start_time=time(15), end_time=time(15, 15)
        ).full_clean()

    def test_the_time_zone_must_be_real(self):
        config = SlaConfiguration.load()

        config.time_zone = "Mars/Olympus"
        with self.assertRaises(ValidationError):
            config.full_clean()

        config.time_zone = "Africa/Kampala"
        config.full_clean()

    def test_a_holiday_date_cannot_repeat(self):
        SlaHoliday.objects.create(date=date(2026, 12, 25), name="Christmas")
        with self.assertRaises(ValidationError):
            SlaHoliday(date=date(2026, 12, 25), name="Again").full_clean()

    def test_default_targets_must_be_positive(self):
        with self.assertRaises(ValidationError):
            SlaDefaultTarget(priority="P1", target_minutes=0).full_clean()