from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from ismp.audit import record_audit
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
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

    def reopened_ticket(self, resolver):
        """A reopened ticket nobody holds, last resolved by `resolver`."""
        incident = self.make_incident(status="REOPENED", assigned_to=None)
        record_audit(
            "incident",
            incident,
            resolver,
            TicketAuditEntry.ACTION_STATUS_CHANGED,
            field="status",
            old_value="IN_PROGRESS",
            new_value="RESOLVED",
        )
        return incident

    def tickets_url(self, incident, action):
        return f"/api/v1/technician/tickets/{incident.ticket_number}/{action}/"

    def test_reopened_ticket_list_leaves_out_the_last_resolver(self):
        lead = make_user(
            "tier2.lead", "Department Supervisor", self.campus, self.department
        )
        incident = self.reopened_ticket(self.officer)
        self.client.force_authenticate(lead)

        response = self.client.get(
            self.tickets_url(incident, "eligible-technicians")
        )

        self.assertEqual(response.status_code, 200)
        ids = [row["technician_id"] for row in response.data["technicians"]]
        self.assertIn(self.other_officer.pk, ids)
        self.assertNotIn(self.officer.pk, ids)
        self.assertTrue(response.data["reopened"])
        self.assertTrue(response.data["last_handled_by"])

    def test_reopened_ticket_cannot_go_back_to_the_last_resolver(self):
        lead = make_user(
            "tier2.lead", "Department Supervisor", self.campus, self.department
        )
        incident = self.reopened_ticket(self.officer)
        self.client.force_authenticate(lead)
        reason = "Sending it to a fresh pair of eyes after the reopen"

        refused = self.client.post(
            self.tickets_url(incident, "reassign"),
            {"technician_id": self.officer.pk, "reason": reason},
            format="json",
        )
        accepted = self.client.post(
            self.tickets_url(incident, "reassign"),
            {"technician_id": self.other_officer.pk, "reason": reason},
            format="json",
        )

        self.assertEqual(refused.status_code, 400)
        self.assertEqual(accepted.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to_id, self.other_officer.pk)

    def test_a_supervisor_can_take_a_reopened_ticket(self):
        lead = make_user(
            "tier2.lead", "Department Supervisor", self.campus, self.department
        )
        incident = self.reopened_ticket(self.officer)
        self.client.force_authenticate(lead)

        response = self.client.post(self.tickets_url(incident, "assign-to-me"))

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to_id, lead.pk)

    def test_an_officer_still_cannot_take_a_reopened_ticket(self):
        incident = self.reopened_ticket(self.officer)
        self.client.force_authenticate(self.other_officer)

        response = self.client.post(self.tickets_url(incident, "assign-to-me"))

        self.assertEqual(response.status_code, 409)
        self.assertIn("supervisor will assign", str(response.data))
        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to_id)

    def test_a_supervisor_who_resolved_it_last_cannot_take_it_again(self):
        lead = make_user(
            "tier2.lead", "Department Supervisor", self.campus, self.department
        )
        incident = self.reopened_ticket(lead)
        self.client.force_authenticate(lead)

        response = self.client.post(self.tickets_url(incident, "assign-to-me"))

        self.assertEqual(response.status_code, 409)
        self.assertIn("resolved this ticket last", str(response.data))
        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to_id)

    def make_incident(self, **overrides):
        fields = {
            "requester":self.requester,
            "department":self.department,
            "category":self.category,
            "subcategory":self.subcategory,
            "campus":self.campus,
            "title":"Broken light",
            "location":"Block A",
            "description":"The light is out.",
            "priority":"P3",
            "sla":"24 hours",
            "ticket_number":"INC-20261024-0001",
        }
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def make_service(self, **overrides):
        fields = {
            "ticket_type":"SERVICE",
            "status":"OPEN",
            "requester":self.requester,
            "department":self.department,
            "campus":self.campus,
            "category":"Electrical",
            "title":"Fit a socket",
            "description":"Please fit a socket.",
            "reportedBy":"requester",
        }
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
        incident = self.make_incident(
            assigned_to=self.officer,
            unpicked_since=timezone.now() - timedelta(minutes=5),
        )
        previous_unpicked_episode = incident.unpicked_episode
        response = self.accept(incident.ticket_number)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "IN_PROGRESS")
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.officer)
        self.assertIsNotNone(incident.accepted_at)
        self.assertIsNone(incident.unpicked_since)
        self.assertEqual(
            incident.unpicked_episode, previous_unpicked_episode + 1
        )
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

    def test_a_supervisor_and_an_administrator_can_pick_up_a_ticket(self):
        for role in ("Department Supervisor", "Administrator"):
            with self.subTest(role=role):
                incident = self.make_incident(
                    ticket_number=f"INC-20261024-{role[:3].upper()}2",
                )
                user = make_user(
                    f"claims.{role[:3].lower()}",
                    role,
                    self.campus,
                    self.department,
                )
                self.client.force_authenticate(user)
                response = self.assign(incident.ticket_number)
                self.assertEqual(response.status_code, 200)
                incident.refresh_from_db()
                self.assertEqual(incident.assigned_to, user)
                self.assertIsNotNone(incident.accepted_at)

    def test_only_roles_that_work_tickets_can_assign_or_accept(self):
        incident = self.make_incident()
        head = make_user(
            "head",
            "Department Head",
            self.campus,
            self.department,
        )
        for user in (self.requester, head, None):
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


class TicketReassignmentTests(APITestCase):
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
        cls.requester = make_user("reassign.requester", "Staff")
        cls.supervisor = make_user(
            "reassign.supervisor",
            "Department Supervisor",
            cls.campus,
            cls.department,
        )
        cls.technician = make_user(
            "reassign.technician",
            "Campus Action Officer",
            cls.campus,
            cls.department,
        )
        cls.other_technician = make_user(
            "reassign.other",
            "Campus Action Officer",
            cls.campus,
            cls.department,
        )
        cls.other_campus_technician = make_user(
            "reassign.other.campus",
            "Campus Action Officer",
            cls.other_campus,
            cls.department,
        )
        cls.other_department_technician = make_user(
            "reassign.other.department",
            "Campus Action Officer",
            cls.campus,
            cls.other_department,
        )

    def setUp(self):
        self.client.force_authenticate(self.supervisor)

    def make_incident(self, **overrides):
        fields = {
            "requester":self.requester,
            "department":self.department,
            "category":self.category,
            "subcategory":self.subcategory,
            "campus":self.campus,
            "title":"Broken light",
            "location":"Block A",
            "description":"The light is out.",
            "priority":"P3",
             "sla":"24 hours",
            "ticket_number":"INC-20261025-0001",
        }
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def make_service(self, **overrides):
        fields = {
            "ticket_type":"SERVICE",
            "status":"OPEN",
            "requester":self.requester,
            "department":self.department,
            "campus":self.campus,
            "category":"Electrical",
            "title":"Fit a socket",
            "description":"Please fit a socket.",
            "reportedBy":"requester",
        }
        fields.update(overrides)
        return ServiceRequest.objects.create(**fields)

    def reassign(self, ticket, data=None):
        number = getattr(ticket, "ticket_number", None) or ticket.ticketNumber
        return self.client.post(
            reverse("ticket-reassign", args=[number]),
            data if data is not None else {
                "technician_id": self.technician.pk,
                "reason": "Workload balancing",
            },
            format="json",
        )

    def eligible_technicians(self, ticket):
        number = getattr(ticket, "ticket_number", None) or ticket.ticketNumber
        return self.client.get(
            reverse("ticket-eligible-technicians", args=[number])
        )

    def test_supervisor_reassigns_incident_and_records_audit_and_notifications(self):
        sla_due_at = timezone.now() + timedelta(hours=3)
        incident = self.make_incident(
            status="IN_PROGRESS",
            assigned_to=self.other_technician,
            accepted_at=timezone.now(),
            sla_due_at=sla_due_at,
            sla_escalation_episode=4,
        )

        response = self.reassign(incident)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["assigned_to_id"], self.technician.pk)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.technician)
        self.assertEqual(incident.status, "IN_PROGRESS")
        self.assertIsNone(incident.accepted_at)
        self.assertEqual(incident.sla_due_at, sla_due_at)
        self.assertEqual(incident.sla_escalation_episode, 5)
        self.assertIsNotNone(incident.unpicked_since)
        self.assertEqual(incident.unpicked_episode, 2)

        entry = TicketAuditEntry.objects.get(
            incident=incident,
            action=TicketAuditEntry.ACTION_REASSIGNED,
        )
        self.assertEqual(entry.actor, self.supervisor)
        self.assertEqual(entry.field, "assigned_to")
        self.assertEqual(entry.old_value, self.other_technician.username)
        self.assertEqual(entry.new_value, self.technician.username)
        self.assertEqual(entry.reason, "Workload balancing")
        self.assertIsNotNone(entry.created_at)

        old_notification = Notification.objects.get(
            user=self.other_technician,
            ticket_number=incident.ticket_number,
        )
        new_notification = Notification.objects.get(
            user=self.technician,
            ticket_number=incident.ticket_number,
        )
        self.assertIn("reassigned", old_notification.message)
        self.assertIn("Reason: Workload balancing", new_notification.message)

    def test_supervisor_reassigns_service_request(self):
        ticket = self.make_service(
            status="PENDING_PARTS",
            assigned_to=self.other_technician,
            accepted_at=timezone.now(),
        )

        response = self.reassign(ticket)

        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.technician)
        self.assertEqual(ticket.status, "PENDING_PARTS")
        self.assertIsNone(ticket.accepted_at)
        self.assertTrue(
            TicketAuditEntry.objects.filter(
                service_request=ticket,
                action=TicketAuditEntry.ACTION_REASSIGNED,
                reason="Workload balancing",
            ).exists()
        )
        self.assertEqual(
            Notification.objects.filter(
                user__in=[self.other_technician, self.technician],
                ticket_number=ticket.ticketNumber,
            ).count(),
            2,
        )

    def test_reassigning_an_unassigned_ticket_notifies_only_new_assignee(self):
        incident = self.make_incident(status="OPEN")

        response = self.reassign(incident)

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.technician)
        self.assertEqual(incident.status, "OPEN")
        self.assertIsNone(incident.accepted_at)
        self.assertFalse(
            Notification.objects.filter(
                ticket_number=incident.ticket_number,
                user=self.other_technician,
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                ticket_number=incident.ticket_number,
                user=self.technician,
            ).exists()
        )
        entry = TicketAuditEntry.objects.get(
            incident=incident,
            action=TicketAuditEntry.ACTION_REASSIGNED,
        )
        self.assertEqual(entry.old_value, "")

    def test_only_management_roles_can_reassign_or_list_technicians(self):
        incident = self.make_incident(assigned_to=self.other_technician)
        for user in (self.requester, self.technician, None):
            self.client.force_authenticate(user)
            with self.subTest(user=user):
                self.assertIn(self.reassign(incident).status_code, (401, 403))
                self.assertIn(
                    self.eligible_technicians(incident).status_code,
                    (401, 403),
                )
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.other_technician)

    def test_department_head_can_list_and_reassign(self):
        incident = self.make_incident(assigned_to=self.other_technician)
        head = make_user(
            "reassign.head",
            "Department Head",
            self.campus,
            self.department,
        )
        self.client.force_authenticate(head)
        self.assertEqual(self.eligible_technicians(incident).status_code, 200)
        self.assertEqual(self.reassign(incident).status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.technician)

    def test_administrator_cannot_reassign_an_assigned_ticket(self):
        administrator = make_user(
            "reassign.admin",
            "Administrator",
            self.campus,
            self.department,
        )
        self.client.force_authenticate(administrator)
        incident = self.make_incident(assigned_to=self.other_technician)

        self.assertEqual(self.eligible_technicians(incident).status_code, 200)
        self.assertEqual(self.reassign(incident).status_code, 403)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.other_technician)

    def escalate(self, incident):
        return IncidentSlaEscalation.objects.create(
            incident=incident,
            episode=incident.sla_escalation_episode,
            event_type=IncidentSlaEscalation.EVENT_BREACHED,
            tier=2,
        )

    def administrator(self):
        return make_user(
            "reassign.admin.escalated",
            "Administrator",
            self.campus,
            self.department,
        )

    def test_administrator_can_reassign_an_escalated_ticket_to_any_officer(self):
        incident = self.make_incident(
            status="IN_PROGRESS",
            assigned_to=self.other_technician,
            accepted_at=timezone.now(),
        )
        self.escalate(incident)
        self.client.force_authenticate(self.administrator())

        listed = {
            row["technician_id"]
            for row in self.eligible_technicians(incident).data["technicians"]
        }
        self.assertIn(self.other_campus_technician.pk, listed)
        self.assertIn(self.other_department_technician.pk, listed)

        response = self.reassign(
            incident,
            {
                "technician_id": self.other_campus_technician.pk,
                "reason": "Escalated, needs a fresh pair of hands",
            },
        )
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.other_campus_technician)

    def test_administrator_is_still_limited_for_a_ticket_that_is_not_escalated(self):
        incident = self.make_incident(
            status="IN_PROGRESS",
            assigned_to=self.other_technician,
            accepted_at=timezone.now(),
        )
        self.client.force_authenticate(self.administrator())

        self.assertEqual(self.reassign(incident).status_code, 403)
        unassigned = self.make_incident(
            ticket_number="INC-20261025-0099", assigned_to=None
        )
        listed = {
            row["technician_id"]
            for row in self.eligible_technicians(unassigned).data["technicians"]
        }
        self.assertNotIn(self.other_campus_technician.pk, listed)

    def test_a_supervisor_stays_within_the_ticket_campus_and_department(self):
        incident = self.make_incident(
            status="IN_PROGRESS",
            assigned_to=self.other_technician,
            accepted_at=timezone.now(),
        )
        self.escalate(incident)

        response = self.reassign(
            incident,
            {
                "technician_id": self.other_campus_technician.pk,
                "reason": "Try another campus",
            },
        )
        self.assertEqual(response.status_code, 400)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.other_technician)

    def test_an_escalation_from_an_earlier_episode_does_not_count(self):
        incident = self.make_incident(
            status="IN_PROGRESS",
            assigned_to=self.other_technician,
            accepted_at=timezone.now(),
            sla_escalation_episode=2,
        )
        IncidentSlaEscalation.objects.create(
            incident=incident,
            episode=1,
            event_type=IncidentSlaEscalation.EVENT_BREACHED,
            tier=2,
        )
        self.client.force_authenticate(self.administrator())
        self.assertEqual(self.reassign(incident).status_code, 403)

    def test_administrator_cannot_reassign_an_assigned_service_request(self):
        ticket = self.make_service(
            assigned_to=self.other_technician, status="IN_PROGRESS"
        )
        self.client.force_authenticate(self.administrator())
        self.assertEqual(self.reassign(ticket).status_code, 403)

    def test_administrator_can_assign_an_unassigned_ticket(self):
        administrator = make_user(
            "reassign.admin",
            "Administrator",
            self.campus,
            self.department,
        )
        self.client.force_authenticate(administrator)
        incident = self.make_incident(assigned_to=None)

        self.assertEqual(self.reassign(incident).status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.technician)

    def test_cross_campus_and_department_targets_are_rejected(self):
        incident = self.make_incident(assigned_to=self.other_technician)
        for technician in (
            self.other_campus_technician,
            self.other_department_technician,
        ):
            with self.subTest(technician=technician):
                response = self.reassign(
                    incident,
                    {
                        "technician_id": technician.pk,
                        "reason": "Workload balancing",
                    },
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("technician_id", response.data)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.other_technician)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_target_must_have_the_technician_role_and_be_active(self):
        staff_user = make_user(
            "reassign.same.scope.staff",
            "Staff",
            self.campus,
            self.department,
        )
        inactive_technician = make_user(
            "reassign.inactive",
            "Campus Action Officer",
            self.campus,
            self.department,
        )
        inactive_technician.is_active = False
        inactive_technician.save(update_fields=["is_active"])
        incident = self.make_incident(assigned_to=self.other_technician)

        for target in (staff_user, inactive_technician):
            with self.subTest(target=target):
                response = self.reassign(
                    incident,
                    {
                        "technician_id": target.pk,
                        "reason": "Workload balancing",
                    },
                )
                self.assertEqual(response.status_code, 400)

        self.assertEqual(TicketAuditEntry.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_invalid_target_missing_reason_and_same_assignee_are_rejected(self):
        incident = self.make_incident(assigned_to=self.other_technician)
        bad_target = self.reassign(
            incident,
            {"technician_id": 999999, "reason": "Workload balancing"},
        )
        self.assertEqual(bad_target.status_code, 400)

        missing_reason = self.reassign(
            incident,
            {"technician_id": self.technician.pk, "reason": "   "},
        )
        self.assertEqual(missing_reason.status_code, 400)
        same_assignee = self.reassign(
            incident,
            {
                "technician_id": self.other_technician.pk,
                "reason": "Workload balancing",
            },
        )
        self.assertEqual(same_assignee.status_code, 409)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_non_reassignable_statuses_are_rejected_for_each_ticket_type(self):
        cases = (
            self.make_incident(
                status="RESOLVED",
                ticket_number="INC-20261025-0101",
                assigned_to=self.other_technician,
            ),
            self.make_incident(
                status="CLOSED",
                ticket_number="INC-20261025-0102",
                assigned_to=self.other_technician,
            ),
            self.make_service(
                status="RESOLVED",
                assigned_to=self.other_technician,
            ),
            self.make_service(
                status="PENDING_APPROVAL",
                assigned_to=self.other_technician,
            ),
        )
        for ticket in cases:
            with self.subTest(ticket=ticket):
                self.assertEqual(self.reassign(ticket).status_code, 409)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_all_reassignable_statuses_remain_unchanged(self):
        incident_statuses = ("OPEN", "IN_PROGRESS", "PENDING", "PENDING_PARTS")
        service_statuses = (
            "SUBMITTED",
            "OPEN",
            "IN_PROGRESS",
            "PENDING_PARTS",
        )
        for index, current_status in enumerate(incident_statuses):
            ticket = self.make_incident(
                status=current_status,
                assigned_to=self.other_technician,
                ticket_number=f"INC-20261025-04{index:02d}",
            )
            with self.subTest(kind="incident", status=current_status):
                self.assertEqual(self.reassign(ticket).status_code, 200)
                ticket.refresh_from_db()
                self.assertEqual(ticket.status, current_status)

        for current_status in service_statuses:
            ticket = self.make_service(
                status=current_status,
                assigned_to=self.other_technician,
            )
            with self.subTest(kind="service", status=current_status):
                self.assertEqual(self.reassign(ticket).status_code, 200)
                ticket.refresh_from_db()
                self.assertEqual(ticket.status, current_status)

    def test_concurrent_assignment_change_prevents_stale_reassignment(self):
        third_technician = make_user(
            "reassign.third",
            "Campus Action Officer",
            self.campus,
            self.department,
        )
        incident = self.make_incident(assigned_to=self.other_technician)
        stale_ticket = Incident.objects.get(pk=incident.pk)
        Incident.objects.filter(pk=incident.pk).update(
            assigned_to=self.technician
        )
        with mock.patch(
            "ismp.ticket_assignment.find_ticket",
            return_value=(KIND_INCIDENT, stale_ticket),
        ):
            response = self.reassign(
                incident,
                {
                    "technician_id": third_technician.pk,
                    "reason": "Workload balancing",
                },
            )
        self.assertEqual(response.status_code, 409)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.technician)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_concurrent_status_change_to_ineligible_status_blocks_reassignment(self):
        third_technician = make_user(
            "reassign.status.race",
            "Campus Action Officer",
            self.campus,
            self.department,
        )
        incident = self.make_incident(
            status="OPEN",
            assigned_to=self.other_technician,
        )
        stale_ticket = Incident.objects.get(pk=incident.pk)
        Incident.objects.filter(pk=incident.pk).update(status="RESOLVED")

        with mock.patch(
            "ismp.ticket_assignment.find_ticket",
            return_value=(KIND_INCIDENT, stale_ticket),
        ):
            response = self.reassign(
                incident,
                {
                    "technician_id": third_technician.pk,
                    "reason": "Workload balancing",
                },
            )

        self.assertEqual(response.status_code, 409)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "RESOLVED")
        self.assertEqual(incident.assigned_to, self.other_technician)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_ticket_outside_supervisors_scope_is_not_found(self):
        incident = self.make_incident(
            campus=self.other_campus,
            ticket_number="INC-20261025-0201",
        )
        response = self.reassign(incident)
        workload = self.eligible_technicians(incident)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(workload.status_code, 404)

    def test_eligible_technicians_include_active_workload_counts(self):
        incident = self.make_incident(
            status="PENDING",
            assigned_to=self.technician,
            ticket_number="INC-20261025-0301",
        )
        self.make_incident(
            status="RESOLVED",
            assigned_to=self.technician,
            ticket_number="INC-20261025-0302",
        )
        self.make_service(status="SUBMITTED", assigned_to=self.technician)
        self.make_service(status="PENDING_PARTS", assigned_to=self.technician)
        self.make_service(
            ticket_type="INCIDENT",
            status="OPEN",
            assigned_to=self.technician,
        )
        response = self.eligible_technicians(incident)

        self.assertEqual(response.status_code, 200)
        technicians = {
            item["technician_id"]: item
            for item in response.data["technicians"]
        }
        self.assertEqual(
            technicians[self.technician.pk]["active_ticket_count"],
            3,
        )
        self.assertNotIn(self.other_campus_technician.pk, technicians)
        self.assertNotIn(self.other_department_technician.pk, technicians)

    def test_invalid_request_payload_is_rejected(self):
        incident = self.make_incident(assigned_to=self.other_technician)
        for data in (
            {},
            {"technician_id": "not-an-id", "reason": "reason"},
            {
                "technician_id": self.technician.pk,
                "reason": "x" * 2001,
            },
        ):
            with self.subTest(data=data):
                self.assertEqual(self.reassign(incident, data).status_code, 400)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)