from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Service,
    ServiceCategory,
    ServiceRequest,
    SlaDefaultTarget,
    SLATarget,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)
from ismp.sla_calendar import add_working_time
from ismp.sla_config import load_calendar
from ismp.ticket_status import KIND_INCIDENT

User = get_user_model()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="test-password")
    UserProfile.objects.create(
        user=user,
        role=role,
        campus=campus,
        department=department,
    )
    return user


class TicketPriorityChangeTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.other_department = Department.objects.create(name="ICT")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.other_campus = Campus.objects.create(name="Kampala")
        cls.category = Category.objects.create(
            department=cls.department,
            name="Electrical",
        )
        cls.subcategory = Subcategory.objects.create(
            category=cls.category,
            name="Lighting",
            priority="P3",
            sla="24 hours",
        )
        cls.service_category = ServiceCategory.objects.create(name="Repairs")
        cls.service = Service.objects.create(
            name="Electrical repair",
            description="Repair electrical equipment.",
            category=cls.service_category,
            department=cls.department,
            approval_person="Supervisor",
            fulfilment_target="2 business days",
        )
        cls.supervisor = make_user(
            "priority.supervisor",
            "Department Supervisor",
            cls.campus,
            cls.department,
        )
        cls.requester = make_user("priority.requester", "Staff")
        cls.officer = make_user(
            "priority.officer",
            "Campus Action Officer",
            cls.campus,
            cls.department,
        )

    def test_priority_change_while_paused_keeps_the_clock_paused(self):
        SLATarget.objects.create(
            category=self.category,
            priority="P1",
            target_minutes=90,
            is_active=True,
        )
        old_due = timezone.now() - timedelta(days=1)
        incident = self.make_incident(
            status="PENDING_PARTS",
            sla_due_at=old_due,
            sla_target_minutes=1440,
            sla_paused_at=timezone.now(),
            sla_remaining_seconds=3600,
        )

        response = self.change_value(incident, "P1")

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.priority, "P1")
        self.assertIsNotNone(incident.sla_paused_at)
        self.assertEqual(incident.sla_target_minutes, 90)
        self.assertEqual(incident.sla_remaining_seconds, 90 * 60)
        self.assertEqual(incident.sla_due_at, old_due)
        self.assertEqual(incident.sla_escalation_episode, 2)

    def setUp(self):
        self.client.force_authenticate(self.supervisor)

    def make_incident(self, **overrides):
        fields = {
            "department": self.department,
            "category": self.category,
            "subcategory": self.subcategory,
            "campus": self.campus,
            "title": "Broken light",
            "location": "Block A",
            "description": "The light is out.",
            "priority": "P3",
            "sla": "24 hours",
            "ticket_number": "INC-20261025-5001",
        }
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def make_service_request(self, **overrides):
        fields = {
            "ticket_type": "SERVICE",
            "status": "SUBMITTED",
            "department": self.department,
            "campus": self.campus,
            "service": self.service,
            "category": "Repairs",
            "title": "Repair a socket",
            "description": "The socket is broken.",
            "reportedBy": "Requester",
            "urgency": "MEDIUM",
        }
        fields.update(overrides)
        return ServiceRequest.objects.create(**fields)

    def change_value(self, ticket, value, reason="Urgent work needs attention"):
        number = (
            ticket.ticket_number
            if isinstance(ticket, Incident)
            else ticket.ticketNumber
        )
        return self.client.patch(
            reverse("ticket-priority-update", args=[number]),
            {"value": value, "reason": reason},
            format="json",
        )

    def test_incident_priority_change_recalculates_sla_from_change_time(self):
        target = SLATarget.objects.create(
            category=self.category,
            priority="P1",
            target_minutes=90,
            is_active=True,
        )
        incident = self.make_incident(
            sla_due_at=timezone.now() + timedelta(days=1)
        )
        previous_event = IncidentSlaEscalation.objects.create(
            incident=incident,
            episode=incident.sla_escalation_episode,
            event_type=IncidentSlaEscalation.EVENT_AT_RISK,
        )
        before_change = timezone.now()

        response = self.change_value(incident, "P1")

        after_change = timezone.now()
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.priority, "P1")
        self.assertEqual(incident.sla_escalation_episode, 2)
        self.assertTrue(
            IncidentSlaEscalation.objects.filter(pk=previous_event.pk).exists()
        )
        calendar = load_calendar()
        budget = timedelta(minutes=target.target_minutes)
        self.assertGreaterEqual(
            incident.sla_due_at,
            add_working_time(before_change, budget, calendar),
        )
        self.assertLessEqual(
            incident.sla_due_at,
            add_working_time(after_change, budget, calendar),
        )
        self.assertEqual(incident.sla_target_minutes, 90)
        self.assertEqual(response.data["field"], "priority")
        self.assertEqual(response.data["priority"], "P1")
        self.assertEqual(response.data["sla_due_at"], incident.sla_due_at)

        entry = TicketAuditEntry.objects.get(
            incident=incident,
            action=TicketAuditEntry.ACTION_PRIORITY_CHANGED,
        )
        self.assertEqual(entry.actor, self.supervisor)
        self.assertEqual(entry.field, "priority")
        self.assertEqual(entry.old_value, "P3")
        self.assertEqual(entry.new_value, "P1")
        self.assertEqual(entry.reason, "Urgent work needs attention")
        self.assertIsNotNone(entry.created_at)

    def test_incident_without_category_target_uses_the_default(self):
        incident = self.make_incident(
            sla_due_at=timezone.now() + timedelta(days=1)
        )

        response = self.change_value(incident, "P2")

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.priority, "P2")
        # No P2 target for this category, so the default (480 minutes) applies.
        self.assertEqual(incident.sla_target_minutes, 480)
        self.assertIsNotNone(incident.sla_due_at)

    def test_incident_with_no_target_and_no_default_clears_old_deadline(self):
        SlaDefaultTarget.objects.filter(priority="P2").delete()
        incident = self.make_incident(
            sla_due_at=timezone.now() + timedelta(days=1)
        )

        response = self.change_value(incident, "P2")

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertIsNone(incident.sla_due_at)
        self.assertIsNone(incident.sla_target_minutes)

    def test_service_request_changes_urgency_without_changing_fulfilment_target(
        self,
    ):
        ticket = self.make_service_request()

        response = self.change_value(ticket, "CRITICAL")

        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.urgency, "CRITICAL")
        self.assertEqual(ticket.service.fulfilment_target, "2 business days")
        self.assertEqual(response.data["field"], "urgency")
        self.assertEqual(response.data["urgency"], "CRITICAL")
        self.assertIsNone(response.data["sla_due_at"])
        entry = TicketAuditEntry.objects.get(
            service_request=ticket,
            action=TicketAuditEntry.ACTION_PRIORITY_CHANGED,
        )
        self.assertEqual(entry.actor, self.supervisor)
        self.assertEqual(entry.field, "urgency")
        self.assertEqual(entry.old_value, "MEDIUM")
        self.assertEqual(entry.new_value, "CRITICAL")
        self.assertEqual(entry.reason, "Urgent work needs attention")
        self.assertIsNotNone(entry.created_at)

    def test_missing_whitespace_reason_and_invalid_values_do_not_change_ticket(
        self,
    ):
        incident = self.make_incident()
        ticket = self.make_service_request()
        cases = (
            (incident, {"value": "P1"}),
            (incident, {"value": "P1", "reason": "   "}),
            (incident, {"value": "CRITICAL", "reason": "Urgent"}),
            (ticket, {"value": "HIGH"}),
            (ticket, {"value": "HIGH", "reason": "  "}),
            (ticket, {"value": "P1", "reason": "Urgent"}),
        )
        for item, payload in cases:
            number = (
                item.ticket_number
                if isinstance(item, Incident)
                else item.ticketNumber
            )
            with self.subTest(ticket=number, payload=payload):
                response = self.client.patch(
                    reverse("ticket-priority-update", args=[number]),
                    payload,
                    format="json",
                )
                self.assertEqual(response.status_code, 400)
        incident.refresh_from_db()
        ticket.refresh_from_db()
        self.assertEqual(incident.priority, "P3")
        self.assertEqual(ticket.urgency, "MEDIUM")
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_only_department_supervisors_can_change_values(self):
        incident = self.make_incident()
        unauthorized_users = (
            self.requester,
            self.officer,
            make_user(
                "priority.admin",
                "Administrator",
                self.campus,
                self.department,
            ),
            None,
        )
        for user in unauthorized_users:
            self.client.force_authenticate(user)
            with self.subTest(user=user):
                response = self.change_value(incident, "P1")
                self.assertIn(response.status_code, (401, 403))
        incident.refresh_from_db()
        self.assertEqual(incident.priority, "P3")
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_department_head_can_change_priority(self):
        incident = self.make_incident()
        head = make_user(
            "priority.head",
            "Department Head",
            self.campus,
            self.department,
        )
        self.client.force_authenticate(head)
        response = self.change_value(incident, "P1")
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.priority, "P1")

    def test_incident_and_service_tickets_outside_scope_are_not_found(self):
        out_of_scope_incident = self.make_incident(
            campus=self.other_campus,
            ticket_number="INC-20261025-5002",
        )
        out_of_scope_request = self.make_service_request(
            department=self.other_department,
        )
        for ticket in (out_of_scope_incident, out_of_scope_request):
            with self.subTest(ticket=ticket):
                response = self.change_value(ticket, "P1")
                self.assertEqual(response.status_code, 404)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_nonexistent_ticket_returns_404(self):
        response = self.client.patch(
            reverse(
                "ticket-priority-update",
                args=["INC-20261025-9999"],
            ),
            {"value": "P1", "reason": "Urgent"},
            format="json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_concurrent_priority_change_rejects_stale_write(self):
        incident = self.make_incident()
        stale_incident = Incident.objects.get(pk=incident.pk)
        Incident.objects.filter(pk=incident.pk).update(priority="P2")

        with mock.patch(
            "ismp.ticket_priority.find_ticket",
            return_value=(KIND_INCIDENT, stale_incident),
        ):
            response = self.change_value(incident, "P1")

        self.assertEqual(response.status_code, 409)
        incident.refresh_from_db()
        self.assertEqual(incident.priority, "P2")
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_same_value_is_rejected_without_audit_entry(self):
        incident = self.make_incident()

        response = self.change_value(incident, "P3")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_service_request_urgency_change_starts_a_fresh_clock(self):
        ticket = self.make_service_request(
            urgency="LOW",
            sla_due_at=timezone.now() + timedelta(days=5),
            sla_target_minutes=1350,
        )

        response = self.change_value(ticket, "CRITICAL")
        self.assertEqual(response.status_code, 200, response.content)
        ticket.refresh_from_db()
        self.assertEqual(ticket.urgency, "CRITICAL")
        self.assertEqual(ticket.sla_target_minutes, 240)
        self.assertIsNotNone(ticket.sla_clock_started_at)
        self.assertIsNone(ticket.sla_paused_at)