from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.test import TestCase

from ismp.sla_clock import pause_clock
from ismp.sla_service import (
    change_urgency_clock,
    priority_for_urgency,
    start_service_clock,
    transition_service_clock,
)

KAMPALA = ZoneInfo("Africa/Kampala")


def at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=KAMPALA)


def ticket(urgency, clock):
    values = {
        "urgency": urgency,
        "sla_due_at": None,
        "sla_paused_at": None,
        "sla_remaining_seconds": None,
        "sla_paused_seconds": 0,
    }
    values.update(clock)
    return SimpleNamespace(**values)


# Monday 2 Nov 2026; the seeded school day has 7.5 working hours.


class ServiceClockTests(TestCase):
    def test_urgency_maps_to_the_four_priorities(self):
        self.assertEqual(priority_for_urgency("CRITICAL"), "P1")
        self.assertEqual(priority_for_urgency("HIGH"), "P2")
        self.assertEqual(priority_for_urgency("MEDIUM"), "P3")
        self.assertEqual(priority_for_urgency("LOW"), "P4")
        self.assertIsNone(priority_for_urgency("URGENT"))

    def test_each_urgency_gets_its_default_budget(self):
        start = at(2, 8)

        critical = start_service_clock("CRITICAL", start)
        medium = start_service_clock("MEDIUM", start)
        low = start_service_clock("LOW", start)

        self.assertEqual(critical["sla_target_minutes"], 240)
        self.assertEqual(critical["sla_due_at"], at(2, 12, 30))
        self.assertEqual(medium["sla_target_minutes"], 450)
        self.assertEqual(medium["sla_due_at"], at(2, 17))
        self.assertEqual(low["sla_target_minutes"], 1350)
        self.assertEqual(low["sla_due_at"], at(4, 17))

    def test_unknown_urgency_gets_no_clock(self):
        clock = start_service_clock("URGENT", at(2, 8))

        self.assertIsNone(clock["sla_due_at"])
        self.assertIsNone(clock["sla_target_minutes"])

    def test_pending_parts_pauses_and_leaving_it_resumes(self):
        t = ticket("CRITICAL", start_service_clock("CRITICAL", at(2, 8)))

        paused = transition_service_clock(
            t, "IN_PROGRESS", "PENDING_PARTS", at(2, 9)
        )
        self.assertEqual(paused["sla_remaining_seconds"], 3 * 3600)
        t.__dict__.update(paused)

        resumed = transition_service_clock(
            t, "PENDING_PARTS", "IN_PROGRESS", at(3, 8)
        )
        self.assertEqual(resumed["sla_due_at"], at(3, 11, 30))
        self.assertIsNone(resumed["sla_paused_at"])

    def test_ordinary_moves_change_nothing(self):
        t = ticket("HIGH", start_service_clock("HIGH", at(2, 8)))

        self.assertEqual(
            transition_service_clock(t, "OPEN", "IN_PROGRESS", at(2, 9)), {}
        )
        self.assertEqual(
            transition_service_clock(t, "IN_PROGRESS", "RESOLVED", at(2, 9)),
            {},
        )

    def test_changing_urgency_starts_a_fresh_clock(self):
        t = ticket("MEDIUM", start_service_clock("MEDIUM", at(2, 8)))

        changed = change_urgency_clock(t, "CRITICAL", at(3, 9))

        self.assertEqual(changed["sla_target_minutes"], 240)
        self.assertEqual(changed["sla_due_at"], at(3, 14, 30))

    def test_changing_urgency_while_paused_stores_the_budget(self):
        t = ticket("MEDIUM", start_service_clock("MEDIUM", at(2, 8)))
        t.__dict__.update(pause_clock(t, at(2, 9)))

        changed = change_urgency_clock(t, "CRITICAL", at(3, 9))

        self.assertEqual(changed["sla_remaining_seconds"], 240 * 60)
        self.assertNotIn("sla_due_at", changed)