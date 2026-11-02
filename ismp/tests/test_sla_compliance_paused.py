from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from ismp.sla_compliance import (
    SLA_BREACHED,
    SLA_MET,
    SLA_NOT_MEASURED,
    SLA_PENDING,
    classify_sla,
)

NOW = datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)
LATE = NOW - timedelta(hours=3)


class ClassifySlaPausedTests(SimpleTestCase):
    def test_a_running_overdue_ticket_is_breached(self):
        self.assertEqual(
            classify_sla(LATE, None, "IN_PROGRESS", now=NOW), SLA_BREACHED
        )

    def test_a_paused_overdue_ticket_is_pending(self):
        self.assertEqual(
            classify_sla(LATE, None, "PENDING", now=NOW, paused_at=NOW),
            SLA_PENDING,
        )

    def test_resolution_is_judged_against_the_deadline(self):
        self.assertEqual(
            classify_sla(NOW, NOW - timedelta(hours=1), "RESOLVED", now=NOW),
            SLA_MET,
        )
        self.assertEqual(
            classify_sla(LATE, NOW, "RESOLVED", now=NOW), SLA_BREACHED
        )

    def test_no_deadline_is_not_measured(self):
        self.assertEqual(
            classify_sla(None, None, "PENDING", now=NOW, paused_at=NOW),
            SLA_NOT_MEASURED,
        )