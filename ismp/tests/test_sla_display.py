from datetime import datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from ismp.sla_calendar import WorkingCalendar
from ismp.sla_display import requester_sla_fields, sla_display_fields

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


def ticket(**values):
    base = {
        "status": "IN_PROGRESS",
        "sla_due_at": at(2, 12, 30),
        "sla_target_minutes": 240,
        "sla_paused_at": None,
        "sla_remaining_seconds": None,
        "resolved_at": None,
    }
    base.update(values)
    return SimpleNamespace(**base)


# Monday 2 Nov 2026. A 4h target started at 08:00 is due at 12:30.


class SlaDisplayTests(SimpleTestCase):
    def test_a_running_ticket(self):
        fields = sla_display_fields(ticket(), at(2, 9), CALENDAR)

        self.assertEqual(
            fields,
            {
                "sla_target_minutes": 240,
                "sla_remaining_minutes": 180,
                "sla_percent_elapsed": 25.0,
                "sla_clock": "running",
                "sla_paused": False,
            },
        )

    def test_an_overdue_ticket_has_negative_time_and_over_100_percent(self):
        # 12:30-13:00 and 14:00-14:30 are 60 working minutes past the deadline.
        fields = sla_display_fields(ticket(), at(2, 14, 30), CALENDAR)

        self.assertEqual(fields["sla_remaining_minutes"], -60)
        self.assertEqual(fields["sla_percent_elapsed"], 125.0)
        self.assertEqual(fields["sla_clock"], "running")

    def test_time_outside_working_hours_does_not_move_the_clock(self):
        before = sla_display_fields(ticket(), at(2, 17), CALENDAR)
        next_morning = sla_display_fields(ticket(), at(3, 7), CALENDAR)

        self.assertEqual(
            before["sla_remaining_minutes"],
            next_morning["sla_remaining_minutes"],
        )

    def test_a_paused_ticket_shows_its_frozen_time(self):
        paused = ticket(
            sla_paused_at=at(2, 9), sla_remaining_seconds=3 * 3600
        )

        fields = sla_display_fields(paused, at(9, 15), CALENDAR)

        self.assertEqual(fields["sla_remaining_minutes"], 180)
        self.assertEqual(fields["sla_percent_elapsed"], 25.0)
        self.assertEqual(fields["sla_clock"], "paused")
        self.assertTrue(fields["sla_paused"])

    def test_a_resolved_ticket_is_measured_at_its_resolution(self):
        done = ticket(status="RESOLVED", resolved_at=at(2, 11))

        fields = sla_display_fields(done, at(5, 9), CALENDAR)

        # 11:00 to 12:30 is 90 working minutes left when it was resolved.
        self.assertEqual(fields["sla_remaining_minutes"], 90)
        self.assertEqual(fields["sla_percent_elapsed"], 62.5)
        self.assertEqual(fields["sla_clock"], "stopped")
        self.assertFalse(fields["sla_paused"])

    def test_a_ticket_resolved_late_shows_negative_time(self):
        late = ticket(status="CLOSED", resolved_at=at(2, 15))

        fields = sla_display_fields(late, at(5, 9), CALENDAR)

        self.assertEqual(fields["sla_remaining_minutes"], -90)
        self.assertEqual(fields["sla_percent_elapsed"], 137.5)

    def test_a_ticket_without_a_deadline_has_no_clock(self):
        fields = sla_display_fields(
            ticket(sla_due_at=None, sla_target_minutes=None),
            at(2, 9),
            CALENDAR,
        )

        self.assertEqual(
            fields,
            {
                "sla_target_minutes": None,
                "sla_remaining_minutes": None,
                "sla_percent_elapsed": None,
                "sla_clock": None,
                "sla_paused": False,
            },
        )

    def test_an_old_ticket_without_a_budget_has_no_percentage(self):
        fields = sla_display_fields(
            ticket(sla_target_minutes=None), at(2, 9), CALENDAR
        )

        self.assertEqual(fields["sla_remaining_minutes"], 180)
        self.assertIsNone(fields["sla_percent_elapsed"])
        self.assertIsNone(fields["sla_target_minutes"])
        self.assertEqual(fields["sla_clock"], "running")

class RequesterFieldsTests(SimpleTestCase):
    def test_a_running_ticket_shows_its_expected_date(self):
        fields = requester_sla_fields(ticket())

        self.assertEqual(fields["sla_due_at"], at(2, 12, 30))
        self.assertFalse(fields["sla_paused"])

    def test_a_ticket_on_hold_hides_the_date(self):
        on_hold = ticket(sla_paused_at=at(2, 9), status="PENDING_PARTS")

        fields = requester_sla_fields(on_hold)

        self.assertIsNone(fields["sla_due_at"])
        self.assertTrue(fields["sla_paused"])

    def test_resolved_and_closed_tickets_show_no_date(self):
        for status in ("RESOLVED", "CLOSED"):
            fields = requester_sla_fields(ticket(status=status))
            self.assertIsNone(fields["sla_due_at"])
            self.assertFalse(fields["sla_paused"])

    def test_a_ticket_without_a_deadline_shows_nothing(self):
        fields = requester_sla_fields(ticket(sla_due_at=None))

        self.assertIsNone(fields["sla_due_at"])