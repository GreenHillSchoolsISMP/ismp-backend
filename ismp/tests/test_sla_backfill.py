from datetime import datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from ismp.sla_backfill import backfill_clock
from ismp.sla_calendar import WorkingCalendar

KAMPALA = ZoneInfo("Africa/Kampala")
SCHOOL_DAY = (
    (time(8), time(10)),
    (time(10, 30), time(13)),
    (time(14), time(17)),
)
CALENDAR = WorkingCalendar(
    tz=KAMPALA, week={day: SCHOOL_DAY for day in range(5)}
)


def at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=KAMPALA)


def incident(status="IN_PROGRESS", created=None, updated=None):
    created = created or at(2, 8)
    return SimpleNamespace(
        status=status, created_at=created, updated_at=updated or created
    )


def entry(action, old, new, when):
    return SimpleNamespace(
        action=action, old_value=old, new_value=new, created_at=when
    )


# Monday 2 Nov 2026. A 240-minute target started at 08:00 is due at 12:30.


class BackfillClockTests(SimpleTestCase):
    def test_an_untouched_ticket_starts_at_creation(self):
        values = backfill_clock(incident(), [], 240, CALENDAR)

        self.assertEqual(values["sla_clock_started_at"], at(2, 8))
        self.assertEqual(values["sla_due_at"], at(2, 12, 30))
        self.assertEqual(values["sla_target_minutes"], 240)
        self.assertIsNone(values["sla_paused_at"])
        self.assertEqual(values["sla_paused_seconds"], 0)

    def test_the_latest_priority_change_restarts_the_clock(self):
        entries = [entry("PRIORITY_CHANGED", "P3", "P1", at(3, 9))]

        values = backfill_clock(incident(), entries, 240, CALENDAR)

        self.assertEqual(values["sla_clock_started_at"], at(3, 9))
        self.assertEqual(values["sla_due_at"], at(3, 14, 30))

    def test_a_reopen_restarts_the_clock(self):
        entries = [entry("STATUS_CHANGED", "RESOLVED", "IN_PROGRESS", at(3, 9))]

        values = backfill_clock(incident(), entries, 240, CALENDAR)

        self.assertEqual(values["sla_clock_started_at"], at(3, 9))

    def test_an_earlier_hold_is_added_to_the_budget(self):
        # Held Monday 09:00 to Tuesday 08:00, written as labels.
        entries = [
            entry("STATUS_CHANGED", "In Progress", "Pending Parts", at(2, 9)),
            entry("STATUS_CHANGED", "Pending Parts", "In Progress", at(3, 8)),
        ]

        values = backfill_clock(incident(), entries, 240, CALENDAR)

        # Same result as pausing with 3h left and resuming Tuesday 08:00.
        self.assertEqual(values["sla_due_at"], at(3, 11, 30))
        self.assertEqual(values["sla_paused_seconds"], 23 * 3600)

    def test_a_ticket_on_hold_now_is_stored_paused(self):
        entries = [
            entry("STATUS_CHANGED", "IN_PROGRESS", "PENDING_PARTS", at(2, 9))
        ]

        values = backfill_clock(
            incident(status="PENDING_PARTS"), entries, 240, CALENDAR
        )

        self.assertEqual(values["sla_paused_at"], at(2, 9))
        self.assertEqual(values["sla_remaining_seconds"], 180 * 60)
        self.assertNotIn("sla_due_at", values)

    def test_a_hold_with_no_audit_entry_uses_the_last_update(self):
        values = backfill_clock(
            incident(status="PENDING", updated=at(2, 9)), [], 240, CALENDAR
        )

        self.assertEqual(values["sla_paused_at"], at(2, 9))
        self.assertEqual(values["sla_remaining_seconds"], 180 * 60)

    def test_a_priority_change_while_paused_gives_the_full_new_budget(self):
        entries = [
            entry("STATUS_CHANGED", "IN_PROGRESS", "PENDING_PARTS", at(2, 9)),
            entry("PRIORITY_CHANGED", "P3", "P1", at(3, 9)),
        ]

        values = backfill_clock(
            incident(status="PENDING_PARTS", updated=at(3, 9)),
            entries,
            90,
            CALENDAR,
        )

        self.assertEqual(values["sla_clock_started_at"], at(3, 9))
        self.assertEqual(values["sla_remaining_seconds"], 90 * 60)