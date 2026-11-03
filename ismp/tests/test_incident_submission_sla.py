from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    SLATarget,
    Subcategory,
)

KAMPALA = ZoneInfo("Africa/Kampala")
MONDAY_8AM = datetime(2026, 11, 2, 8, 0, tzinfo=KAMPALA)
MONDAY_6PM = datetime(2026, 11, 2, 18, 0, tzinfo=KAMPALA)


def at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=KAMPALA)


class IncidentSubmissionSlaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.campus = Campus.objects.create(name="Main")
        cls.department = Department.objects.create(name="Estates")
        cls.category = Category.objects.create(
            department=cls.department, name="Repairs"
        )
        cls.subcategory = Subcategory.objects.create(
            category=cls.category, name="Door", priority="P2", sla="8h"
        )

    def submit(self, moment):
        payload = {
            "department": self.department.pk,
            "category": self.category.pk,
            "subcategory": self.subcategory.pk,
            "campus": self.campus.pk,
            "title": "Broken door",
            "location": "Block A",
            "description": "The door will not close.",
            "reporter_name": "Test Reporter",
            "reporter_email": "reporter@example.com",
            "consent_given": True,
        }
        with patch("django.utils.timezone.now", return_value=moment):
            return APIClient().post(
                reverse("incident-submit"), payload, format="json"
            )

    def test_the_default_target_starts_a_working_time_clock(self):
        response = self.submit(MONDAY_8AM)

        self.assertEqual(response.status_code, 201, response.content)
        incident = Incident.objects.get()
        self.assertEqual(incident.sla_target_minutes, 480)
        self.assertEqual(incident.sla_clock_started_at, MONDAY_8AM)
        # 8h from Monday 08:00: the 7.5h day, then 30 minutes on Tuesday.
        self.assertEqual(incident.sla_due_at, at(3, 8, 30))
        self.assertIsNone(incident.sla_paused_at)
        self.assertEqual(incident.sla_paused_seconds, 0)

    def test_a_category_target_wins_over_the_default(self):
        SLATarget.objects.create(
            category=self.category,
            priority="P2",
            target_minutes=120,
            is_active=True,
        )

        self.submit(MONDAY_8AM)

        incident = Incident.objects.get()
        self.assertEqual(incident.sla_target_minutes, 120)
        self.assertEqual(incident.sla_due_at, at(2, 10))

    def test_a_ticket_submitted_after_hours_starts_next_morning(self):
        self.submit(MONDAY_6PM)

        incident = Incident.objects.get()
        # Counting starts Tuesday 08:00, so 8h ends Wednesday 08:30.
        self.assertEqual(incident.sla_due_at, at(4, 8, 30))

    def test_the_response_includes_the_clock_fields(self):
        response = self.submit(MONDAY_8AM)

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data["sla_clock"], "running")
        self.assertEqual(response.data["sla_target_minutes"], 480)
        self.assertFalse(response.data["sla_paused"])