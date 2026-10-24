from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Notification,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

User = get_user_model()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class TicketStatusUpdateTests(APITestCase):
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
        cls.requester = make_user("requester", "Staff")
        cls.officer = make_user(
            "officer", "Campus Action Officer", cls.campus, cls.department
        )

    def setUp(self):
        self.client.force_authenticate(self.officer)

    def make_incident(self, **overrides):
        fields = dict(
            requester=self.requester,
            department=self.department,
            category=self.category,
            subcategory=self.subcategory,
            campus=self.campus,
            title="Broken light",
            location="Block A",
            description="The light is out.",
            priority="P3",
            sla="24 hours",
            ticket_number="INC-20261024-0001",
        )
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def make_service(self, **overrides):
        fields = dict(
            ticket_type="SERVICE",
            status="OPEN",
            requester=self.requester,
            department=self.department,
            campus=self.campus,
            category="Electrical",
            title="Fit a socket",
            description="Please fit a socket.",
            reportedBy="requester",
        )
        fields.update(overrides)
        return ServiceRequest.objects.create(**fields)

    def patch(self, ticket_number, **payload):
        url = reverse("ticket-status-update", args=[ticket_number])
        return self.client.patch(url, payload, format="json")

    def test_incident_moves_to_in_progress_and_requester_is_notified(self):
        incident = self.make_incident()
        response = self.patch(incident.ticket_number, status="IN_PROGRESS")
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "IN_PROGRESS")
        note = Notification.objects.get(
            user=self.requester, ticket_number=incident.ticket_number
        )
        self.assertIn("In Progress", note.title)

    def test_service_request_moves_to_pending_parts(self):
        ticket = self.make_service()
        response = self.patch(ticket.ticketNumber, status="PENDING_PARTS")
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "PENDING_PARTS")

    def test_resolving_requires_a_summary(self):
        incident = self.make_incident()
        for payload in (
            {"status": "RESOLVED"},
            {"status": "RESOLVED", "resolution_summary": "   "},
        ):
            response = self.patch(incident.ticket_number, **payload)
            self.assertEqual(response.status_code, 400)
            self.assertIn("resolution_summary", response.data)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")
        self.assertFalse(
            Notification.objects.filter(
                ticket_number=incident.ticket_number
            ).exists()
        )

    def test_resolving_stores_summary_and_notifies(self):
        ticket = self.make_service()
        response = self.patch(
            ticket.ticketNumber,
            status="RESOLVED",
            resolution_summary="Socket fitted.",
        )
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "RESOLVED")
        self.assertEqual(ticket.resolution_summary, "Socket fitted.")
        self.assertIsNotNone(ticket.resolved_at)
        note = Notification.objects.get(
            user=self.requester, ticket_number=ticket.ticketNumber
        )
        self.assertIn("Socket fitted.", note.message)

    def test_other_statuses_are_rejected(self):
        incident = self.make_incident()
        for value in ("OPEN", "CLOSED", "PENDING", "NONSENSE"):
            with self.subTest(status=value):
                response = self.patch(incident.ticket_number, status=value)
                self.assertEqual(response.status_code, 400)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")