from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Subcategory,
    UserProfile,
)

User = get_user_model()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="test-password")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class HeadEscalationQueueTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.other_department = Department.objects.create(name="ICT")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.other_campus = Campus.objects.create(name="Kampala")
        cls.category = Category.objects.create(
            department=cls.department, name="Electrical"
        )
        cls.other_category = Category.objects.create(
            department=cls.other_department, name="Network"
        )
        cls.subcategory = Subcategory.objects.create(
            category=cls.category, name="Lighting", priority="P3", sla="24 hours"
        )
        cls.other_subcategory = Subcategory.objects.create(
            category=cls.other_category, name="Wifi", priority="P3", sla="24 hours"
        )
        cls.head = make_user("q.head", "Department Head", None, cls.department)
        cls.other_head = make_user(
            "q.head.other", "Department Head", None, cls.other_department
        )
        cls.supervisor = make_user(
            "q.sup", "Department Supervisor", cls.campus, cls.department
        )
        cls.officer = make_user(
            "q.officer", "Campus Action Officer", cls.campus, cls.department
        )
        cls.admin = make_user("q.admin", "Administrator")

        cls.n = 0

    def make_event(self, event_type, campus=None, department=None, status="OPEN"):
        type(self).n += 1
        department = department or self.department
        incident = Incident.objects.create(
            department=department,
            category=self.category if department == self.department else self.other_category,
            subcategory=self.subcategory if department == self.department else self.other_subcategory,
            campus=campus or self.campus,
            title="Broken light",
            location="Block A",
            description="x",
            priority="P1",
            sla="2 hours",
            status=status,
            ticket_number=f"INC-Q-{self.n}",
        )
        return IncidentSlaEscalation.objects.create(
            incident=incident,
            episode=incident.sla_escalation_episode,
            event_type=event_type,
        )

    def queue_ids(self, user):
        self.client.force_authenticate(user)
        response = self.client.get(reverse("sla-escalation-queue"))
        self.assertEqual(response.status_code, 200)
        return {item["id"] for item in response.data["results"]}

    def acknowledge(self, user, event):
        self.client.force_authenticate(user)
        return self.client.post(
            reverse("sla-escalation-acknowledge", args=[event.pk])
        )

    def test_head_sees_tier_three_for_own_department_on_every_campus(self):
        here = self.make_event("TIER3_ELAPSED")
        elsewhere = self.make_event("TIER3_OVERDUE", campus=self.other_campus)
        manual = self.make_event("MANUAL_TIER3")

        self.assertEqual(
            self.queue_ids(self.head), {here.pk, elsewhere.pk, manual.pk}
        )

    def test_head_does_not_see_tier_two_or_other_departments(self):
        tier_two = self.make_event("TIER2_ELAPSED")
        other_dept = self.make_event(
            "TIER3_ELAPSED", department=self.other_department
        )

        ids = self.queue_ids(self.head)

        self.assertNotIn(tier_two.pk, ids)
        self.assertNotIn(other_dept.pk, ids)

    def test_head_does_not_see_resolved_tickets(self):
        resolved = self.make_event("TIER3_ELAPSED", status="RESOLVED")
        self.assertNotIn(resolved.pk, self.queue_ids(self.head))

    def test_head_can_acknowledge_tier_three_only_in_own_department(self):
        mine = self.make_event("TIER3_ELAPSED")
        tier_two = self.make_event("TIER2_ELAPSED")
        foreign = self.make_event(
            "TIER3_ELAPSED", department=self.other_department
        )

        self.assertEqual(self.acknowledge(self.head, mine).status_code, 200)
        self.assertEqual(self.acknowledge(self.head, tier_two).status_code, 404)
        self.assertEqual(self.acknowledge(self.head, foreign).status_code, 404)
        self.assertEqual(self.acknowledge(self.head, mine).status_code, 409)
        mine.refresh_from_db()
        self.assertEqual(mine.acknowledged_by, self.head)

    def test_supervisor_still_sees_own_campus_and_department_only(self):
        same = self.make_event("TIER2_ELAPSED")
        other_campus = self.make_event(
            "TIER2_ELAPSED", campus=self.other_campus
        )

        ids = self.queue_ids(self.supervisor)

        self.assertIn(same.pk, ids)
        self.assertNotIn(other_campus.pk, ids)

    def test_administrator_sees_everything(self):
        a = self.make_event("TIER2_ELAPSED")
        b = self.make_event(
            "TIER3_ELAPSED",
            campus=self.other_campus,
            department=self.other_department,
        )

        self.assertTrue({a.pk, b.pk} <= self.queue_ids(self.admin))

    def test_officer_is_still_refused(self):
        self.client.force_authenticate(self.officer)
        response = self.client.get(reverse("sla-escalation-queue"))
        self.assertEqual(response.status_code, 403)

    def test_manual_escalation_shows_reason_and_who_escalated(self):
        incident_event = self.make_event("MANUAL_TIER3")
        incident_event.reason = "Needs budget approval"
        incident_event.escalated_by = self.supervisor
        incident_event.save()

        self.client.force_authenticate(self.head)
        item = self.client.get(reverse("sla-escalation-queue")).data[
            "results"
        ][0]

        self.assertEqual(item["note"], "Needs budget approval")
        self.assertEqual(item["escalated_by_name"], "q.sup")
        self.assertEqual(item["incident_campus"], "Kibuli")