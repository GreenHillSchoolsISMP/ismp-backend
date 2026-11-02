from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.test import TestCase

from ismp.models import Category, SLATarget
from ismp.sla_clock import (
    change_priority_clock,
    pause_clock,
    resume_clock,
    start_clock,
)

KAMPALA = ZoneInfo("Africa/Kampala")


def at(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=KAMPALA)


def incident(clock, category_id=None):
    """A stand-in for an incident carrying the clock fields."""
    values = {
        "category_id": category_id,
        "sla_due_at": None,
        "sla_paused_at": None,
        "sla_remaining_seconds": None,
    }
    values.update(clock)
    return SimpleNamespace(**values)


# 2 Nov 2026 is a Monday. The seeded week is 08:00-10:00, 10:30-13:00 and
# 14:00-17:00 (7.5 working hours a day), Monday to Friday.


class StartClockTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.electrical = Category.objects.create(name="Electrical")
        cls.plumbing = Category.objects.create(name="Plumbing")

    def test_a_default_target_is_used_when_the_category_has_none(self):
        clock = start_clock(self.plumbing.pk, "P3", at(2026, 11, 2, 8))

        self.assertEqual(clock["sla_target_minutes"], 1440)
        self.assertEqual(clock["sla_due_at"], at(2026, 11, 5, 9, 30))
        self.assertEqual(clock["sla_clock_started_at"], at(2026, 11, 2, 8))
        self.assertIsNone(clock["sla_paused_at"])

    def test_a_category_target_wins(self):
        SLATarget.objects.create(
            category=self.electrical, priority="P1", target_minutes=120
        )

        clock = start_clock(self.electrical.pk, "P1", at(2026, 11, 2, 8))

        self.assertEqual(clock["sla_target_minutes"], 120)
        self.assertEqual(clock["sla_due_at"], at(2026, 11, 2, 10))

    def test_an_unknown_priority_gets_no_clock(self):
        clock = start_clock(self.plumbing.pk, "P9", at(2026, 11, 2, 8))

        self.assertIsNone(clock["sla_due_at"])
        self.assertIsNone(clock["sla_target_minutes"])

    def test_a_ticket_submitted_after_hours_starts_next_morning(self):
        clock = start_clock(self.plumbing.pk, "P1", at(2026, 11, 2, 18))

        self.assertEqual(clock["sla_due_at"], at(2026, 11, 3, 12, 30))


class PauseAndResumeTests(TestCase):
    def setUp(self):
        category = Category.objects.create(name="Plumbing")
        clock = start_clock(category.pk, "P1", at(2026, 11, 2, 8))
        self.ticket = incident(clock, category.pk)  # due Monday 12:30

    def test_pausing_freezes_the_working_time_left(self):
        paused = pause_clock(self.ticket, at(2026, 11, 2, 9))

        # 09:00-10:00 and 10:30-12:30 is 3 working hours.
        self.assertEqual(paused["sla_remaining_seconds"], 3 * 3600)
        self.assertEqual(paused["sla_paused_at"], at(2026, 11, 2, 9))

    def test_resuming_counts_the_time_left_from_the_resume_moment(self):
        paused = pause_clock(self.ticket, at(2026, 11, 2, 9))
        self.ticket.__dict__.update(paused)

        resumed = resume_clock(self.ticket, at(2026, 11, 3, 8))

        # 2h to 10:00, then the last hour from 10:30.
        self.assertEqual(resumed["sla_due_at"], at(2026, 11, 3, 11, 30))
        self.assertIsNone(resumed["sla_paused_at"])
        self.assertIsNone(resumed["sla_remaining_seconds"])

    def test_time_spent_paused_does_not_count(self):
        paused = pause_clock(self.ticket, at(2026, 11, 2, 9))
        self.ticket.__dict__.update(paused)

        resumed = resume_clock(self.ticket, at(2026, 11, 9, 8))

        self.assertEqual(resumed["sla_due_at"], at(2026, 11, 9, 11, 30))

    def test_pausing_an_overdue_ticket_leaves_nothing_left(self):
        paused = pause_clock(self.ticket, at(2026, 11, 2, 15))

        self.assertEqual(paused["sla_remaining_seconds"], 0)
        self.ticket.__dict__.update(paused)
        resumed = resume_clock(self.ticket, at(2026, 11, 3, 9))
        self.assertEqual(resumed["sla_due_at"], at(2026, 11, 3, 9))

    def test_pausing_twice_changes_nothing(self):
        self.ticket.__dict__.update(pause_clock(self.ticket, at(2026, 11, 2, 9)))

        self.assertEqual(pause_clock(self.ticket, at(2026, 11, 2, 11)), {})

    def test_resuming_a_running_clock_changes_nothing(self):
        self.assertEqual(resume_clock(self.ticket, at(2026, 11, 2, 9)), {})

    def test_a_ticket_without_a_deadline_cannot_be_paused(self):
        bare = incident({}, None)

        self.assertEqual(pause_clock(bare, at(2026, 11, 2, 9)), {})


class ChangePriorityTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Plumbing")

    def test_a_running_ticket_gets_a_fresh_clock(self):
        clock = start_clock(self.category.pk, "P3", at(2026, 11, 2, 8))
        ticket = incident(clock, self.category.pk)  # due Thursday 09:30

        changed = change_priority_clock(ticket, "P1", at(2026, 11, 3, 9))

        # 1h to 10:00, 2.5h to 13:00, then 30 minutes after lunch.
        self.assertEqual(changed["sla_due_at"], at(2026, 11, 3, 14, 30))
        self.assertEqual(changed["sla_target_minutes"], 240)
        self.assertEqual(changed["sla_clock_started_at"], at(2026, 11, 3, 9))

    def test_a_paused_ticket_stores_the_target_and_stays_paused(self):
        clock = start_clock(self.category.pk, "P3", at(2026, 11, 2, 8))
        ticket = incident(clock, self.category.pk)
        ticket.__dict__.update(pause_clock(ticket, at(2026, 11, 2, 15)))

        changed = change_priority_clock(ticket, "P1", at(2026, 11, 3, 9))

        self.assertEqual(changed["sla_remaining_seconds"], 240 * 60)
        self.assertEqual(changed["sla_target_minutes"], 240)
        self.assertNotIn("sla_due_at", changed)
        self.assertNotIn("sla_paused_at", changed)

        ticket.__dict__.update(changed)
        resumed = resume_clock(ticket, at(2026, 11, 4, 8, 30))
        self.assertEqual(resumed["sla_due_at"], at(2026, 11, 4, 13))

    def test_a_priority_without_a_target_removes_the_clock(self):
        clock = start_clock(self.category.pk, "P3", at(2026, 11, 2, 8))
        ticket = incident(clock, self.category.pk)

        changed = change_priority_clock(ticket, "P9", at(2026, 11, 3, 9))

        self.assertIsNone(changed["sla_due_at"])