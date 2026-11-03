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
    transition_clock,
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
        "sla_paused_seconds": 0,
    }
    values.update(clock)
    return SimpleNamespace(**values)

class MultiplePauseCycleTests(TestCase):
    def test_two_pause_cycles_keep_the_right_deadline_and_total(self):
        category = Category.objects.create(name="Plumbing")
        ticket = incident(
            start_clock(category.pk, "P1", at(2026, 11, 2, 8)), category.pk
        )  # due Monday 12:30

        ticket.__dict__.update(pause_clock(ticket, at(2026, 11, 2, 9)))
        self.assertEqual(ticket.sla_remaining_seconds, 3 * 3600)
        ticket.__dict__.update(resume_clock(ticket, at(2026, 11, 3, 8)))
        self.assertEqual(ticket.sla_due_at, at(2026, 11, 3, 11, 30))
        self.assertEqual(ticket.sla_paused_seconds, 23 * 3600)

        ticket.__dict__.update(pause_clock(ticket, at(2026, 11, 3, 11)))
        self.assertEqual(ticket.sla_remaining_seconds, 30 * 60)
        ticket.__dict__.update(resume_clock(ticket, at(2026, 11, 4, 9)))
        self.assertEqual(ticket.sla_due_at, at(2026, 11, 4, 9, 30))
        self.assertEqual(ticket.sla_paused_seconds, (23 + 22) * 3600)

    def test_a_fresh_clock_resets_the_paused_total(self):
        clock = start_clock(None, "P9", at(2026, 11, 2, 8))
        self.assertEqual(clock["sla_paused_seconds"], 0)


# 2 Nov 2026 is a Monday. The seeded week is 08:00-10:00, 10:30-13:00 and
# 14:00-17:00 (7.5 working hours a day), Monday to Friday.


class StartClockTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.electrical = Category.objects.create(name="Electrical")
        cls.plumbing = Category.objects.create(name="Plumbing")

    def test_a_default_target_is_used_when_the_category_has_none(self):
        clock = start_clock(self.plumbing.pk, "P3", at(2026, 11, 2, 8))

        self.assertEqual(clock["sla_target_minutes"], 450)
        self.assertEqual(clock["sla_due_at"], at(2026, 11, 2, 17))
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

class TransitionClockTests(TestCase):
    def setUp(self):
        category = Category.objects.create(name="Plumbing")
        clock = start_clock(category.pk, "P1", at(2026, 11, 2, 8))
        self.ticket = incident(clock, category.pk)  # due Monday 12:30
        self.ticket.priority = "P1"

    def paused_at(self, moment):
        self.ticket.__dict__.update(pause_clock(self.ticket, moment))

    def test_entering_pending_pauses_the_clock(self):
        changes = transition_clock(
            self.ticket, "IN_PROGRESS", "PENDING", at(2026, 11, 2, 9)
        )

        self.assertEqual(changes["sla_remaining_seconds"], 3 * 3600)
        self.assertEqual(changes["sla_paused_at"], at(2026, 11, 2, 9))

    def test_moving_between_the_two_pending_statuses_changes_nothing(self):
        self.paused_at(at(2026, 11, 2, 9))

        self.assertEqual(
            transition_clock(
                self.ticket, "PENDING", "PENDING_PARTS", at(2026, 11, 2, 10)
            ),
            {},
        )

    def test_leaving_pending_resumes_the_clock(self):
        self.paused_at(at(2026, 11, 2, 9))

        changes = transition_clock(
            self.ticket, "PENDING", "IN_PROGRESS", at(2026, 11, 3, 8)
        )

        self.assertEqual(changes["sla_due_at"], at(2026, 11, 3, 11, 30))
        self.assertIsNone(changes["sla_paused_at"])

    def test_ordinary_moves_change_nothing(self):
        self.assertEqual(
            transition_clock(
                self.ticket, "OPEN", "IN_PROGRESS", at(2026, 11, 2, 9)
            ),
            {},
        )

    def test_resolving_a_running_ticket_leaves_the_deadline_alone(self):
        self.assertEqual(
            transition_clock(
                self.ticket, "IN_PROGRESS", "RESOLVED", at(2026, 11, 2, 11)
            ),
            {},
        )

    def test_resolving_a_paused_ticket_with_time_left_is_on_time(self):
        self.paused_at(at(2026, 11, 2, 9))
        resolved_at = at(2026, 11, 3, 8)

        changes = transition_clock(
            self.ticket, "PENDING", "RESOLVED", resolved_at
        )

        self.assertIsNone(changes["sla_paused_at"])
        self.assertEqual(changes["sla_due_at"], at(2026, 11, 3, 11, 30))
        self.assertLessEqual(resolved_at, changes["sla_due_at"])

    def test_resolving_a_paused_overdue_ticket_keeps_it_breached(self):
        self.paused_at(at(2026, 11, 2, 15))

        changes = transition_clock(
            self.ticket, "PENDING", "RESOLVED", at(2026, 11, 3, 9)
        )

        self.assertNotIn("sla_due_at", changes)
        self.assertIsNone(changes["sla_paused_at"])

    def test_reopening_starts_a_fresh_clock(self):
        changes = transition_clock(
            self.ticket, "RESOLVED", "IN_PROGRESS", at(2026, 11, 3, 9)
        )

        self.assertEqual(changes["sla_due_at"], at(2026, 11, 3, 14, 30))
        self.assertEqual(changes["sla_clock_started_at"], at(2026, 11, 3, 9))
        self.assertIsNone(changes["sla_paused_at"])

    def test_reopening_straight_into_pending_starts_paused(self):
        changes = transition_clock(
            self.ticket, "RESOLVED", "PENDING", at(2026, 11, 3, 9)
        )

        self.assertEqual(changes["sla_paused_at"], at(2026, 11, 3, 9))
        self.assertEqual(changes["sla_remaining_seconds"], 240 * 60)

    def test_resolved_to_closed_changes_nothing(self):
        self.assertEqual(
            transition_clock(
                self.ticket, "RESOLVED", "CLOSED", at(2026, 11, 3, 9)
            ),
            {},
        )

    def test_a_ticket_without_a_deadline_is_left_alone(self):
        bare = incident({}, None)
        bare.priority = "P1"

        self.assertEqual(
            transition_clock(bare, "OPEN", "PENDING", at(2026, 11, 2, 9)), {}
        )
        self.assertEqual(
            transition_clock(bare, "PENDING", "RESOLVED", at(2026, 11, 2, 9)),
            {},
        )

class TransferClockTests(TestCase):
    def test_a_transfer_uses_the_new_categorys_target(self):
        old = Category.objects.create(name="Old")
        new = Category.objects.create(name="New")
        SLATarget.objects.create(
            category=new, priority="P1", target_minutes=60, is_active=True
        )
        ticket = incident(
            start_clock(old.pk, "P3", at(2026, 11, 2, 8)), old.pk
        )

        changed = change_priority_clock(
            ticket, "P1", at(2026, 11, 3, 9), category_id=new.pk
        )

        self.assertEqual(changed["sla_target_minutes"], 60)
        self.assertEqual(changed["sla_due_at"], at(2026, 11, 3, 10))

    def test_a_paused_transfer_stores_the_new_budget(self):
        old = Category.objects.create(name="Old")
        new = Category.objects.create(name="New")
        SLATarget.objects.create(
            category=new, priority="P1", target_minutes=60, is_active=True
        )
        ticket = incident(
            start_clock(old.pk, "P3", at(2026, 11, 2, 8)), old.pk
        )
        ticket.__dict__.update(pause_clock(ticket, at(2026, 11, 2, 9)))

        changed = change_priority_clock(
            ticket, "P1", at(2026, 11, 3, 9), category_id=new.pk
        )

        self.assertEqual(changed["sla_remaining_seconds"], 3600)
        self.assertNotIn("sla_due_at", changed)