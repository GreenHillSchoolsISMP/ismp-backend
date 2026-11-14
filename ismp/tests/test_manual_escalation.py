from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Notification,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)

User = get_user_model()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="test-password")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class ManualEscalationTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.other_department = Department.objects.create(name="ICT")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.other_campus = Campus.objects.create(name="Kampala")
        cls.category = Category.objects.create(
            department=cls.department, name="Electrical"
        )
        cls.subcategory = Subcategory.objects.create(
            category=cls.category,
            name="Lighting",
            priority="P3",
            sla="24 hours",
        )
        cls.officer = make_user(
            "esc.officer", "Campus Action Officer", cls.campus, cls.department
        )
        cls.other_campus_officer = make_user(
            "esc.officer.other",
            "Campus Action Officer",
            cls.other_campus,
            cls.department,
        )
        cls.supervisor = make_user(
            "esc.supervisor",
            "Department Supervisor",
            cls.campus,
            cls.department,
        )
        cls.other_campus_supervisor = make_user(
            "esc.supervisor.other",
            "Department Supervisor",
            cls.other_campus,
            cls.department,
        )
        cls.head = make_user(
            "esc.head", "Department Head", None, cls.department
        )
        cls.other_head = make_user(
            "esc.head.other", "Department Head", None, cls.other_department
        )
        cls.admin = make_user("esc.admin", "Administrator")
        cls.staff = make_user("esc.staff", "Staff")

    def setUp(self):
        self.number = 0

    def make_incident(self, **overrides):
        self.number += 1
        fields = {
            "department": self.department,
            "category": self.category,
            "subcategory": self.subcategory,
            "campus": self.campus,
            "title": "Broken light",
            "location": "Block A",
            "description": "Light is out",
            "priority": "P3",
            "sla": "24 hours",
            "status": "OPEN",
            "ticket_number": f"INC-ESC-{self.number}",
        }
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def escalate(self, user, incident, **body):
        self.client.force_authenticate(user)
        return self.client.post(
            reverse("ticket-escalate", args=[incident.ticket_number]),
            body,
            format="json",
        )

    def notified(self, event):
        return set(
            Notification.objects.filter(sla_escalation=event).values_list(
                "user__username", flat=True
            )
        )

    def test_officer_escalates_to_tier_two_and_supervisors_are_told(self):
        incident = self.make_incident()

        response = self.escalate(
            self.officer, incident, reason="Cannot fix this alone"
        )

        self.assertEqual(response.status_code, 201)
        event = IncidentSlaEscalation.objects.get(incident=incident)
        self.assertEqual(event.event_type, "MANUAL_TIER2")
        self.assertEqual(event.tier, 2)
        self.assertEqual(event.reason, "Cannot fix this alone")
        self.assertEqual(event.escalated_by, self.officer)
        self.assertEqual(self.notified(event), {"esc.supervisor"})

    def test_supervisor_escalates_to_tier_three(self):
        incident = self.make_incident()

        response = self.escalate(
            self.supervisor, incident, reason="Needs budget approval"
        )

        self.assertEqual(response.status_code, 201)
        event = IncidentSlaEscalation.objects.get(incident=incident)
        self.assertEqual(event.event_type, "MANUAL_TIER3")
        self.assertEqual(event.tier, 3)
        # The department's head and the administrator, not another
        # department's head and not the person who escalated.
        self.assertEqual(self.notified(event), {"esc.head", "esc.admin"})

    def test_notification_text_names_who_escalated_and_why(self):
        incident = self.make_incident()
        self.escalate(self.supervisor, incident, reason="Needs budget")
        event = IncidentSlaEscalation.objects.get(incident=incident)

        notification = Notification.objects.get(
            sla_escalation=event, user=self.head
        )

        self.assertIn("escalated manually", notification.message)
        self.assertIn("Needs budget", notification.message)
        self.assertIn("Tier 3", notification.message)

    def test_administrator_must_choose_a_tier(self):
        incident = self.make_incident()

        missing = self.escalate(self.admin, incident, reason="Urgent")
        chosen = self.escalate(self.admin, incident, reason="Urgent", tier=2)

        self.assertEqual(missing.status_code, 400)
        self.assertEqual(chosen.status_code, 201)
        event = IncidentSlaEscalation.objects.get(incident=incident)
        self.assertEqual(event.event_type, "MANUAL_TIER2")

    def test_reason_is_required(self):
        incident = self.make_incident()

        blank = self.escalate(self.officer, incident, reason="   ")
        absent = self.escalate(self.officer, incident)

        self.assertEqual(blank.status_code, 400)
        self.assertEqual(absent.status_code, 400)
        self.assertFalse(
            IncidentSlaEscalation.objects.filter(incident=incident).exists()
        )

    def test_same_tier_cannot_be_escalated_twice(self):
        incident = self.make_incident()

        first = self.escalate(self.officer, incident, reason="First")
        second = self.escalate(self.officer, incident, reason="Again")

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(
            IncidentSlaEscalation.objects.filter(incident=incident).count(), 1
        )

    def test_both_tiers_can_be_used_on_one_ticket(self):
        incident = self.make_incident()

        tier_two = self.escalate(self.officer, incident, reason="Help")
        tier_three = self.escalate(self.supervisor, incident, reason="More")

        self.assertEqual(tier_two.status_code, 201)
        self.assertEqual(tier_three.status_code, 201)

    def test_resolved_and_closed_tickets_cannot_be_escalated(self):
        for state in ("RESOLVED", "CLOSED"):
            incident = self.make_incident(status=state)

            response = self.escalate(self.officer, incident, reason="Late")

            self.assertEqual(response.status_code, 409)

    def test_ticket_outside_the_callers_campus_is_not_found(self):
        incident = self.make_incident()

        response = self.escalate(
            self.other_campus_officer, incident, reason="Not mine"
        )

        self.assertEqual(response.status_code, 404)

    def test_roles_without_escalation_rights_are_refused(self):
        incident = self.make_incident()

        for user in (self.staff, self.head):
            response = self.escalate(user, incident, reason="No")
            self.assertEqual(response.status_code, 403)

    def test_anonymous_user_is_refused(self):
        incident = self.make_incident()
        self.client.force_authenticate(None)

        response = self.client.post(
            reverse("ticket-escalate", args=[incident.ticket_number]),
            {"reason": "x"},
            format="json",
        )

        self.assertIn(response.status_code, (401, 403))

    def test_escalation_is_audited_with_the_reason(self):
        incident = self.make_incident()

        self.escalate(self.officer, incident, reason="Cannot fix this alone")

        entry = TicketAuditEntry.objects.get(
            ticket_number=incident.ticket_number,
            action=TicketAuditEntry.ACTION_SLA_ESCALATED,
        )
        self.assertEqual(entry.actor, self.officer)
        self.assertEqual(entry.new_value, "Escalated to Tier 2 manually")
        self.assertEqual(entry.reason, "Cannot fix this alone")