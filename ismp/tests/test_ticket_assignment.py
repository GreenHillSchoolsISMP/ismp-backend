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
    Notification,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)
from ismp.ticket_status import KIND_INCIDENT

User = get_user_model()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class TicketAssignmentTests(APITestCase):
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
        cls.other_officer = make_user(
            "other.officer",
            "Campus Action Officer",
            cls.campus,
            cls.department,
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

    def assign(self, ticket_number):
        url = reverse("ticket-self-assign", args=[ticket_number])
        return self.client.post(url, format="json")

    def accept(self, ticket_number):
        url = reverse("ticket-accept", args=[ticket_number])
        return self.client.post(url, format="json")

    # --- Self-assign -------------------------------------------------------

    def test_officer_can_self_assign_an_unassigned_incident(self):
        incident = self.make_incident()
        response = self.assign(incident.ticket_number)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["assigned_to_id"], self.officer.pk)
        self.assertEqual(response.data["status"], "IN_PROGRESS")
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.officer)
        self.assertIsNotNone(incident.accepted_at)
        self.assertEqual(incident.status, "IN_PROGRESS")

        entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_SELF_ASSIGNED
        )
        self.assertEqual(entry.actor, self.officer)
        self.assertEqual(entry.field, "assigned_to")
        self.assertEqual(entry.new_value, "officer")

        status_entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_STATUS_CHANGED
        )
        self.assertEqual(status_entry.actor, self.officer)
        self.assertEqual(status_entry.field, "status")
        self.assertEqual(status_entry.old_value, "OPEN")
        self.assertEqual(status_entry.new_value, "IN_PROGRESS")

        note = Notification.objects.get(
            user=self.requester, ticket_number=incident.ticket_number
        )
        self.assertIn("In Progress", note.title)

    def test_officer_can_self_assign_an_unassigned_service_request(self):
        ticket = self.make_service()
        response = self.assign(ticket.ticketNumber)
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.officer)
        self.assertIsNotNone(ticket.accepted_at)
        self.assertEqual(ticket.status, "IN_PROGRESS")
        entry = TicketAuditEntry.objects.get(
            service_request=ticket,
            action=TicketAuditEntry.ACTION_SELF_ASSIGNED,
        )
        self.assertEqual(entry.actor, self.officer)

    def test_second_officer_cannot_claim_an_assigned_ticket(self):
        incident = self.make_incident()
        self.assertEqual(self.assign(incident.ticket_number).status_code, 200)
        entries_after_first_claim = TicketAuditEntry.objects.count()

        self.client.force_authenticate(self.other_officer)
        response = self.assign(incident.ticket_number)
        self.assertEqual(response.status_code, 409)
        self.assertIn("someone else", response.data["detail"])
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.officer)
        self.assertEqual(
            TicketAuditEntry.objects.count(), entries_after_first_claim
        )

    def test_officer_cannot_claim_the_same_ticket_twice(self):
        incident = self.make_incident()
        self.assertEqual(self.assign(incident.ticket_number).status_code, 200)
        entries_after_first_claim = TicketAuditEntry.objects.count()

        response = self.assign(incident.ticket_number)
        self.assertEqual(response.status_code, 409)
        self.assertIn("already assigned to you", response.data["detail"])
        self.assertEqual(
            TicketAuditEntry.objects.count(), entries_after_first_claim
        )

    def test_stale_read_cannot_double_claim(self):
        """Another officer wins between the lookup and the claim."""
        incident = self.make_incident()
        stale = Incident.objects.get(pk=incident.pk)
        Incident.objects.filter(pk=incident.pk).update(
            assigned_to=self.other_officer
        )

        with mock.patch(
            "ismp.ticket_assignment.find_ticket",
            return_value=(KIND_INCIDENT, stale),
        ):
            response = self.assign(incident.ticket_number)

        self.assertEqual(response.status_code, 409)
        self.assertIn("someone else", response.data["detail"])
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.other_officer)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    # --- Accept ------------------------------------------------------------

    def test_officer_can_accept_a_ticket_assigned_to_them(self):
        incident = self.make_incident(assigned_to=self.officer)
        response = self.accept(incident.ticket_number)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "IN_PROGRESS")
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.officer)
        self.assertIsNotNone(incident.accepted_at)
        self.assertEqual(incident.status, "IN_PROGRESS")

        entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_ACCEPTED
        )
        self.assertEqual(entry.actor, self.officer)
        self.assertEqual(entry.field, "accepted_at")
        self.assertTrue(
            TicketAuditEntry.objects.filter(
                incident=incident,
                action=TicketAuditEntry.ACTION_STATUS_CHANGED,
                old_value="OPEN",
                new_value="IN_PROGRESS",
            ).exists()
        )

    def test_officer_can_accept_an_assigned_service_request(self):
        ticket = self.make_service(assigned_to=self.officer)
        response = self.accept(ticket.ticketNumber)
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertIsNotNone(ticket.accepted_at)
        self.assertEqual(ticket.status, "IN_PROGRESS")
        entry = TicketAuditEntry.objects.get(
            service_request=ticket, action=TicketAuditEntry.ACTION_ACCEPTED
        )
        self.assertEqual(entry.actor, self.officer)

    def test_claiming_a_submitted_service_request_starts_it(self):
        ticket = self.make_service(status="SUBMITTED")
        response = self.assign(ticket.ticketNumber)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "IN_PROGRESS")
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "IN_PROGRESS")

    def test_waiting_and_started_tickets_keep_their_status_when_claimed(self):
        cases = (
            ("INC-20261024-0201", "PENDING"),
            ("INC-20261024-0202", "PENDING_PARTS"),
            ("INC-20261024-0203", "IN_PROGRESS"),
        )
        for number, current_status in cases:
            with self.subTest(status=current_status):
                incident = self.make_incident(
                    status=current_status, ticket_number=number
                )
                response = self.assign(number)
                self.assertEqual(response.status_code, 200)
                incident.refresh_from_db()
                self.assertEqual(incident.status, current_status)
                self.assertEqual(incident.assigned_to, self.officer)
                self.assertFalse(
                    TicketAuditEntry.objects.filter(
                        incident=incident,
                        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
                    ).exists()
                )
                self.assertFalse(
                    Notification.objects.filter(ticket_number=number).exists()
                )

    def test_cannot_accept_a_ticket_that_is_not_assigned_to_you(self):
        assigned_elsewhere = self.make_incident(assigned_to=self.other_officer)
        unassigned = self.make_incident(ticket_number="INC-20261024-0002")
        for ticket in (assigned_elsewhere, unassigned):
            with self.subTest(ticket=ticket.ticket_number):
                response = self.accept(ticket.ticket_number)
                self.assertEqual(response.status_code, 409)
                self.assertIn("not assigned to you", response.data["detail"])
                ticket.refresh_from_db()
                self.assertIsNone(ticket.accepted_at)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_cannot_accept_the_same_ticket_twice(self):
        incident = self.make_incident(
            assigned_to=self.officer, accepted_at=timezone.now()
        )
        response = self.accept(incident.ticket_number)
        self.assertEqual(response.status_code, 409)
        self.assertIn("already accepted", response.data["detail"])
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    # --- Blocked tickets ---------------------------------------------------

    def test_closed_resolved_and_awaiting_approval_cannot_be_claimed(self):
        cases = [
            self.make_incident(status="CLOSED", ticket_number="INC-20261024-0101"),
            self.make_incident(
                status="RESOLVED", ticket_number="INC-20261024-0102"
            ),
            self.make_service(status="PENDING_APPROVAL"),
        ]
        for ticket in cases:
            number = getattr(ticket, "ticket_number", None) or ticket.ticketNumber
            with self.subTest(ticket=number):
                response = self.assign(number)
                self.assertEqual(response.status_code, 409)
                ticket.refresh_from_db()
                self.assertIsNone(ticket.assigned_to_id)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_a_resolved_ticket_cannot_be_accepted(self):
        incident = self.make_incident(
            status="RESOLVED", assigned_to=self.officer
        )
        response = self.accept(incident.ticket_number)
        self.assertEqual(response.status_code, 409)
        incident.refresh_from_db()
        self.assertIsNone(incident.accepted_at)

    # --- Access and scope --------------------------------------------------

    def test_only_campus_action_officers_can_assign_or_accept(self):
        incident = self.make_incident()
        supervisor = make_user(
            "supervisor",
            "Department Supervisor",
            self.campus,
            self.department,
        )
        for user in (self.requester, supervisor, None):
            self.client.force_authenticate(user)
            for action in (self.assign, self.accept):
                with self.subTest(user=user, action=action.__name__):
                    response = action(incident.ticket_number)
                    self.assertIn(response.status_code, (401, 403))
        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to_id)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_tickets_outside_the_officers_scope_are_not_found(self):
        other_campus = self.make_incident(
            campus=self.other_campus, ticket_number="INC-20261024-0002"
        )
        other_department = self.make_service(department=self.other_department)
        numbers = (
            other_campus.ticket_number,
            other_department.ticketNumber,
            "INC-20261024-9999",
        )
        for number in numbers:
            for action in (self.assign, self.accept):
                with self.subTest(ticket=number, action=action.__name__):
                    self.assertEqual(action(number).status_code, 404)
        other_campus.refresh_from_db()
        other_department.refresh_from_db()
        self.assertIsNone(other_campus.assigned_to_id)
        self.assertIsNone(other_department.assigned_to_id)