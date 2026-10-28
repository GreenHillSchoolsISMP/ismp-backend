from datetime import timedelta

from django.test import SimpleTestCase
from django.utils import timezone

from ismp.sla_compliance import (
    SLA_BREACHED,
    SLA_MET,
    SLA_NOT_MEASURED,
    SLA_PENDING,
    classify_sla,
)


class ClassifyUnmeasuredTests(SimpleTestCase):
    def test_no_due_date_is_not_measured(self):
        self.assertEqual(
            classify_sla(None, None, "OPEN"),
            SLA_NOT_MEASURED,
        )

    def test_no_due_date_is_not_measured_even_when_resolved(self):
        self.assertEqual(
            classify_sla(None, timezone.now(), "RESOLVED"),
            SLA_NOT_MEASURED,
        )

    def test_closed_without_resolved_time_is_not_measured(self):
        due = timezone.now() - timedelta(hours=1)

        self.assertEqual(
            classify_sla(due, None, "CLOSED"),
            SLA_NOT_MEASURED,
        )

    def test_resolved_status_without_resolved_time_is_not_measured(self):
        due = timezone.now() + timedelta(hours=1)

        self.assertEqual(
            classify_sla(due, None, "RESOLVED"),
            SLA_NOT_MEASURED,
        )


class ClassifyResolvedTests(SimpleTestCase):
    def setUp(self):
        self.due = timezone.now()

    def test_resolved_before_due_date_is_met(self):
        resolved = self.due - timedelta(minutes=1)

        self.assertEqual(
            classify_sla(self.due, resolved, "RESOLVED"),
            SLA_MET,
        )

    def test_resolved_exactly_at_due_date_is_met(self):
        self.assertEqual(
            classify_sla(self.due, self.due, "RESOLVED"),
            SLA_MET,
        )

    def test_resolved_after_due_date_is_breached(self):
        resolved = self.due + timedelta(seconds=1)

        self.assertEqual(
            classify_sla(self.due, resolved, "RESOLVED"),
            SLA_BREACHED,
        )

    def test_resolved_time_wins_over_status(self):
        resolved = self.due - timedelta(minutes=5)

        self.assertEqual(
            classify_sla(self.due, resolved, "IN_PROGRESS"),
            SLA_MET,
        )


class ClassifyOpenTests(SimpleTestCase):
    def setUp(self):
        self.now = timezone.now()

    def test_open_before_due_date_is_pending(self):
        due = self.now + timedelta(minutes=1)

        self.assertEqual(
            classify_sla(due, None, "OPEN", now=self.now),
            SLA_PENDING,
        )

    def test_open_exactly_at_due_date_is_pending(self):
        self.assertEqual(
            classify_sla(self.now, None, "OPEN", now=self.now),
            SLA_PENDING,
        )

    def test_open_after_due_date_is_breached(self):
        due = self.now - timedelta(seconds=1)

        self.assertEqual(
            classify_sla(due, None, "OPEN", now=self.now),
            SLA_BREACHED,
        )

    def test_every_active_status_is_measured(self):
        past_due = self.now - timedelta(hours=1)
        future_due = self.now + timedelta(hours=1)
        for status in (
            "SUBMITTED",
            "PENDING_APPROVAL",
            "OPEN",
            "IN_PROGRESS",
            "PENDING_PARTS",
        ):
            with self.subTest(status=status):
                self.assertEqual(
                    classify_sla(past_due, None, status, now=self.now),
                    SLA_BREACHED,
                )
                self.assertEqual(
                    classify_sla(future_due, None, status, now=self.now),
                    SLA_PENDING,
                )

    def test_default_now_uses_the_current_time(self):
        past_due = timezone.now() - timedelta(hours=1)
        future_due = timezone.now() + timedelta(hours=1)

        self.assertEqual(
            classify_sla(past_due, None, "OPEN"),
            SLA_BREACHED,
        )
        self.assertEqual(
            classify_sla(future_due, None, "OPEN"),
            SLA_PENDING,
        )
