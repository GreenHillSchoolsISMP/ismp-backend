from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from django.test import SimpleTestCase

from ismp.ticket_search import sla_state

NOW = datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)


def ticket(**values):
    base = {
        "status": "IN_PROGRESS",
        "sla_due_at": NOW + timedelta(hours=5),
        "sla_paused_at": None,
        "esc_at_risk": False,
    }
    base.update(values)
    return SimpleNamespace(**base)


class SlaStateTests(SimpleTestCase):
    def test_a_running_overdue_ticket_is_breached(self):
        late = ticket(sla_due_at=NOW - timedelta(minutes=1))
        self.assertEqual(sla_state(late, NOW), "BREACHED")

    def test_a_paused_overdue_ticket_is_not_breached(self):
        late = ticket(
            sla_due_at=NOW - timedelta(hours=3), sla_paused_at=NOW
        )
        self.assertEqual(sla_state(late, NOW), "ON_TRACK")

    def test_at_risk_and_on_track(self):
        self.assertEqual(sla_state(ticket(), NOW), "ON_TRACK")
        self.assertEqual(
            sla_state(ticket(esc_at_risk=True), NOW), "AT_RISK"
        )

    def test_no_deadline_and_resolved(self):
        self.assertEqual(sla_state(ticket(sla_due_at=None), NOW), "NO_SLA")
        self.assertIsNone(sla_state(ticket(status="RESOLVED"), NOW))