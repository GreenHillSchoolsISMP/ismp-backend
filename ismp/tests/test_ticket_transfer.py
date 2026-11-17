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
    Notification,
    Service,
    ServiceCategory,
    ServiceRequest,
    SLATarget,
    Subcategory,
    SuggestedResolver,
    TicketAuditEntry,
    UserProfile,
)
from ismp.sla_calendar import add_working_time
from ismp.sla_config import load_calendar
from ismp.ticket_status import KIND_INCIDENT

User = get_user_model()

URL_NAME = "ticket-transfer"


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="test-pass-123")
    UserProfile.objects.create(
        user=user,
        role=role,
        campus=campus,
        department=department,
    )
    return user


class TicketTransferTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Maintenance")
        cls.other_department = Department.objects.create(name="ICT")
        cls.campus = Campus.objects.create(name="Buwaate")
        cls.other_campus = Campus.objects.create(name="Kansanga")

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
        cls.other_category = Category.objects.create(
            department=cls.other_department,
            name="Network",
        )
        cls.other_subcategory = Subcategory.objects.create(
            category=cls.other_category,
            name="Cabling",
            priority="P2",
            sla="8 hours",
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
        cls.other_service = Service.objects.create(
            name="Network setup",
            description="Set up network equipment.",
            category=cls.service_category,
            department=cls.other_department,
            approval_person="Supervisor",
            fulfilment_target="3 business days",
        )

        cls.supervisor = make_user(
            "transfer.supervisor",
            "Department Supervisor",
            cls.campus,
            cls.department,
        )
        cls.other_supervisor = make_user(
            "transfer.other.supervisor",
            "Department Supervisor",
            cls.campus,
            cls.other_department,
        )
        cls.officer = make_user(
            "transfer.officer",
            "Campus Action Officer",
            cls.campus,
            cls.department,
        )
        cls.other_officer = make_user(
            "transfer.other.officer",
            "Campus Action Officer",
            cls.campus,
            cls.other_department,
        )
        cls.technician = make_user(
            "transfer.technician",
            "Campus Action Officer",
            cls.campus,
            cls.department,
        )
        cls.requester = make_user("transfer.requester", "Staff")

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
            "ticket_number": "INC-20261101-7001",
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

    def transfer(self, ticket, **payload):
        number = (
            ticket.ticket_number
            if isinstance(ticket, Incident)
            else ticket.ticketNumber
        )
        return self.client.post(
            reverse(URL_NAME, args=[number]),
            payload,
            format="json",
        )

    def incident_payload(self, **overrides):
        payload = {
            "department_id": self.other_department.pk,
            "campus_id": self.campus.pk,
            "reason": "The ticket belongs to the network team.",
            "category_id": self.other_category.pk,
            "subcategory_id": self.other_subcategory.pk,
        }
        payload.update(overrides)
        return payload

    def service_payload(self, **overrides):
        payload = {
            "department_id": self.other_department.pk,
            "campus_id": self.campus.pk,
            "reason": "The request belongs to the network team.",
            "service_id": self.other_service.pk,
        }
        payload.update(overrides)
        return payload

    # --- Transfer scenarios ------------------------------------------------

    def test_department_only_transfer_moves_ticket_to_new_team(self):
        incident = self.make_incident()

        response = self.transfer(incident, **self.incident_payload())

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.other_department)
        self.assertEqual(incident.campus, self.campus)
        self.assertEqual(incident.category, self.other_category)
        self.assertEqual(incident.subcategory, self.other_subcategory)
        self.assertEqual(response.data["ticket_number"], incident.ticket_number)
        self.assertEqual(response.data["kind"], KIND_INCIDENT)
        self.assertEqual(
            response.data["department_id"], self.other_department.pk
        )
        self.assertEqual(response.data["campus_id"], self.campus.pk)

    def test_campus_only_transfer_keeps_department_and_routing(self):
        incident = self.make_incident()

        response = self.transfer(
            incident,
            department_id=self.department.pk,
            campus_id=self.other_campus.pk,
            reason="The fault is on the Kansanga campus.",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)
        self.assertEqual(incident.campus, self.other_campus)
        self.assertEqual(incident.category, self.category)
        self.assertEqual(incident.subcategory, self.subcategory)
        self.assertEqual(incident.priority, "P3")
        self.assertEqual(incident.sla, "24 hours")

    def test_department_and_campus_transfer_updates_both_fields(self):
        incident = self.make_incident()

        response = self.transfer(
            incident,
            **self.incident_payload(campus_id=self.other_campus.pk),
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.other_department)
        self.assertEqual(incident.campus, self.other_campus)

    def test_service_request_department_transfer_requires_new_service(self):
        ticket = self.make_service_request()

        response = self.transfer(ticket, **self.service_payload())

        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.department, self.other_department)
        self.assertEqual(ticket.service, self.other_service)
        self.assertEqual(response.data["kind"], "service")

    def test_service_request_without_campus_can_be_transferred(self):
        # A campus-less ticket is outside every campus-scoped queue, so only
        # an Administrator can reach it; the missing campus also means there
        # is no old team to notify.
        administrator = make_user("transfer.campusless.admin", "Administrator")
        ticket = self.make_service_request(campus=None)
        self.client.force_authenticate(administrator)

        response = self.transfer(
            ticket, **self.service_payload(campus_id=self.campus.pk)
        )

        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.department, self.other_department)
        self.assertEqual(ticket.campus, self.campus)
        self.assertEqual(
            Notification.objects.filter(user=self.other_officer).count(), 1
        )
        self.assertEqual(
            Notification.objects.filter(user=self.officer).count(), 0
        )

    def test_same_destination_is_rejected_without_changes(self):
        incident = self.make_incident()

        response = self.transfer(
            incident,
            department_id=self.department.pk,
            campus_id=self.campus.pk,
            reason="No move needed.",
        )

        self.assertEqual(response.status_code, 400)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    # --- Validation -------------------------------------------------------

    def test_department_transfer_requires_destination_category_and_subcategory(
        self,
    ):
        incident = self.make_incident()
        cases = (
            {"category_id": None, "subcategory_id": None},
            {"subcategory_id": None},
            {"category_id": None},
        )
        for overrides in cases:
            payload = self.incident_payload()
            payload.update(overrides)
            payload = {
                key: value
                for key, value in payload.items()
                if value is not None
            }
            with self.subTest(payload=payload):
                response = self.transfer(incident, **payload)
                self.assertEqual(response.status_code, 400)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_incident_category_must_belong_to_destination_department(self):
        incident = self.make_incident()

        response = self.transfer(
            incident,
            **self.incident_payload(
                category_id=self.category.pk,
                subcategory_id=self.subcategory.pk,
            ),
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("category_id", response.data)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)

    def test_incident_subcategory_must_belong_to_selected_category(self):
        incident = self.make_incident()
        other_subcategory = Subcategory.objects.create(
            category=self.other_category,
            name="Wireless",
            priority="P4",
            sla="48 hours",
        )

        response = self.transfer(
            incident,
            **self.incident_payload(
                subcategory_id=self.subcategory.pk,
            ),
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("subcategory_id", response.data)
        incident.refresh_from_db()
        self.assertEqual(incident.subcategory, self.subcategory)
        self.assertNotEqual(incident.subcategory, other_subcategory)

    def test_service_request_department_transfer_requires_service(self):
        ticket = self.make_service_request()
        payload = self.service_payload()
        payload.pop("service_id")

        response = self.transfer(ticket, **payload)

        self.assertEqual(response.status_code, 400)
        self.assertIn("service_id", response.data)
        ticket.refresh_from_db()
        self.assertEqual(ticket.department, self.department)

    def test_service_must_belong_to_destination_department(self):
        ticket = self.make_service_request()

        response = self.transfer(
            ticket,
            **self.service_payload(service_id=self.service.pk),
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("service_id", response.data)
        ticket.refresh_from_db()
        self.assertEqual(ticket.service, self.service)

    def test_incident_and_service_fields_are_not_interchangeable(self):
        incident = self.make_incident()
        ticket = self.make_service_request()

        incident_response = self.transfer(
            incident,
            **self.incident_payload(service_id=self.other_service.pk),
        )
        service_response = self.transfer(
            ticket,
            **self.service_payload(category_id=self.other_category.pk),
        )

        self.assertEqual(incident_response.status_code, 400)
        self.assertEqual(service_response.status_code, 400)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_reason_is_mandatory(self):
        incident = self.make_incident()
        cases = (
            ("missing", None),
            ("blank", ""),
            ("whitespace", "   "),
        )
        for label, reason in cases:
            payload = self.incident_payload()
            if reason is None:
                payload.pop("reason")
            else:
                payload["reason"] = reason
            with self.subTest(case=label):
                response = self.transfer(incident, **payload)
                self.assertEqual(response.status_code, 400)
                self.assertIn("reason", response.data)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_reason_longer_than_the_limit_is_rejected(self):
        incident = self.make_incident()

        response = self.transfer(
            incident,
            **self.incident_payload(reason="x" * 2001),
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("reason", response.data)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)

    def test_unknown_destination_department_or_campus_is_rejected(self):
        incident = self.make_incident()

        department_response = self.transfer(
            incident, **self.incident_payload(department_id=999999)
        )
        campus_response = self.transfer(
            incident, **self.incident_payload(campus_id=999999)
        )

        self.assertEqual(department_response.status_code, 400)
        self.assertIn("department_id", department_response.data)
        self.assertEqual(campus_response.status_code, 400)
        self.assertIn("campus_id", campus_response.data)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_resolved_ticket_cannot_be_transferred(self):
        incident = self.make_incident(status="RESOLVED")

        response = self.transfer(incident, **self.incident_payload())

        self.assertEqual(response.status_code, 409)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    # --- Permissions ------------------------------------------------------

    def test_administrator_can_transfer_any_ticket(self):
        administrator = make_user("transfer.admin", "Administrator")
        incident = self.make_incident(
            department=self.other_department,
            category=self.other_category,
            subcategory=self.other_subcategory,
            campus=self.other_campus,
            ticket_number="INC-20261101-7002",
        )
        self.client.force_authenticate(administrator)

        response = self.transfer(
            incident,
            department_id=self.department.pk,
            campus_id=self.campus.pk,
            reason="Returned to the maintenance team.",
            category_id=self.category.pk,
            subcategory_id=self.subcategory.pk,
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)

    def test_roles_without_transfer_rights_are_rejected(self):
        incident = self.make_incident()
        unauthorized_users = (
            self.officer,
            self.requester,
            
            None,
        )
        for user in unauthorized_users:
            self.client.force_authenticate(user)
            with self.subTest(user=user):
                response = self.transfer(incident, **self.incident_payload())
                self.assertIn(response.status_code, (401, 403))
        self.client.force_authenticate(self.supervisor)
        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_department_head_can_transfer(self):
        incident = self.make_incident()
        head = make_user(
            "transfer.head",
            "Department Head",
            self.campus,
            self.department,
        )
        self.client.force_authenticate(head)
        response = self.transfer(incident, **self.incident_payload())
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertNotEqual(incident.department, self.department)

    def test_supervisor_can_only_transfer_tickets_in_their_scope(self):
        out_of_scope = self.make_incident(
            department=self.other_department,
            category=self.other_category,
            subcategory=self.other_subcategory,
            ticket_number="INC-20261101-7003",
        )

        response = self.transfer(out_of_scope, **self.incident_payload())

        self.assertEqual(response.status_code, 404)
        out_of_scope.refresh_from_db()
        self.assertEqual(out_of_scope.department, self.other_department)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    def test_unknown_ticket_returns_404(self):
        response = self.client.post(
            reverse(URL_NAME, args=["INC-20261101-9999"]),
            self.incident_payload(),
            format="json",
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)

    # --- Notifications ----------------------------------------------------

    def test_old_and_receiving_teams_are_notified(self):
        incident = self.make_incident()

        response = self.transfer(incident, **self.incident_payload())

        self.assertEqual(response.status_code, 200)
        old_team = set(
            Notification.objects.filter(user=self.officer).values_list(
                "message", flat=True
            )
        )
        new_team = set(
            Notification.objects.filter(
                user=self.other_officer
            ).values_list("message", flat=True)
        )
        self.assertEqual(len(old_team), 1)
        self.assertEqual(len(new_team), 1)
        self.assertIn("Maintenance, Buwaate", old_team.pop())
        self.assertIn("ICT, Buwaate", new_team.pop())
        self.assertEqual(
            Notification.objects.filter(user=self.other_supervisor).count(), 1
        )

    def test_initiating_user_and_requester_are_not_notified(self):
        incident = self.make_incident()

        self.transfer(incident, **self.incident_payload())

        self.assertFalse(
            Notification.objects.filter(user=self.supervisor).exists()
        )
        self.assertFalse(
            Notification.objects.filter(user=self.requester).exists()
        )

    def test_campus_only_transfer_notifies_the_other_campus_team(self):
        other_campus_officer = make_user(
            "transfer.kansanga.officer",
            "Campus Action Officer",
            self.other_campus,
            self.department,
        )
        incident = self.make_incident()

        response = self.transfer(
            incident,
            department_id=self.department.pk,
            campus_id=self.other_campus.pk,
            reason="The fault is on the Kansanga campus.",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Notification.objects.filter(user=other_campus_officer).count(), 1
        )
        self.assertEqual(
            Notification.objects.filter(user=self.officer).count(), 1
        )

    # --- Audit history ----------------------------------------------------

    def test_each_changed_field_is_recorded_in_the_audit_trail(self):
        incident = self.make_incident(assigned_to=self.technician)

        self.transfer(incident, **self.incident_payload())

        entries = {
            entry.field: entry
            for entry in TicketAuditEntry.objects.filter(incident=incident)
        }
        self.assertEqual(
            set(entries),
            {"department", "category", "subcategory", "assigned_to"},
        )
        self.assertEqual(entries["department"].old_value, "Maintenance")
        self.assertEqual(entries["department"].new_value, "ICT")
        self.assertEqual(entries["category"].old_value, "Electrical")
        self.assertEqual(entries["category"].new_value, "Network")
        self.assertEqual(entries["subcategory"].old_value, "Lighting")
        self.assertEqual(entries["subcategory"].new_value, "Cabling")
        self.assertEqual(entries["assigned_to"].new_value, "")
        for entry in entries.values():
            self.assertEqual(
                entry.action, TicketAuditEntry.ACTION_TRANSFERRED
            )
            self.assertEqual(entry.actor, self.supervisor)
            self.assertEqual(
                entry.reason, "The ticket belongs to the network team."
            )

    def test_campus_only_transfer_records_only_the_campus_change(self):
        incident = self.make_incident()

        self.transfer(
            incident,
            department_id=self.department.pk,
            campus_id=self.other_campus.pk,
            reason="Wrong campus.",
        )

        entries = list(
            TicketAuditEntry.objects.filter(incident=incident)
        )
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].field, "campus")
        self.assertEqual(entries[0].old_value, "Buwaate")
        self.assertEqual(entries[0].new_value, "Kansanga")

    def test_existing_audit_history_is_preserved(self):
        incident = self.make_incident()
        previous = TicketAuditEntry.objects.create(
            incident=incident,
            actor=self.supervisor,
            action=TicketAuditEntry.ACTION_ACCEPTED,
            field="status",
            old_value="OPEN",
            new_value="IN_PROGRESS",
        )

        self.transfer(incident, **self.incident_payload())

        self.assertTrue(
            TicketAuditEntry.objects.filter(pk=previous.pk).exists()
        )
        self.assertGreater(TicketAuditEntry.objects.count(), 1)

    def test_technician_assignment_metadata_is_cleared(self):
        incident = self.make_incident(
            assigned_to=self.technician,
            auto_assigned=True,
            accepted_at=timezone.now(),
            routing_reason="Auto-assigned to the electrical officer.",
        )

        response = self.transfer(incident, **self.incident_payload())

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to)
        self.assertFalse(incident.auto_assigned)
        self.assertIsNone(incident.accepted_at)
        self.assertEqual(incident.routing_reason, "")
        self.assertEqual(response.data["assigned_to_id"], None)
        self.assertEqual(response.data["assigned_to_name"], "")

    def test_suggested_resolvers_are_cleared(self):
        incident = self.make_incident()
        SuggestedResolver.objects.create(
            incident=incident,
            resolver=self.technician,
        )

        response = self.transfer(incident, **self.incident_payload())

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            SuggestedResolver.objects.filter(incident=incident).exists()
        )

    # --- SLA --------------------------------------------------------------

    def test_sla_deadline_is_recalculated_when_the_subcategory_changes(self):
        target = SLATarget.objects.create(
            category=self.other_category,
            priority="P2",
            target_minutes=120,
            is_active=True,
        )
        incident = self.make_incident(
            sla_due_at=timezone.now() + timedelta(days=2)
        )
        before_transfer = timezone.now()

        response = self.transfer(incident, **self.incident_payload())

        after_transfer = timezone.now()
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.priority, "P2")
        self.assertEqual(incident.sla, "8 hours")
        self.assertEqual(incident.sla_escalation_episode, 2)
        calendar = load_calendar()
        budget = timedelta(minutes=target.target_minutes)
        self.assertGreaterEqual(
            incident.sla_due_at,
            add_working_time(before_transfer, budget, calendar),
        )
        self.assertLessEqual(
            incident.sla_due_at,
            add_working_time(after_transfer, budget, calendar),
        )
        self.assertEqual(incident.sla_target_minutes, 120)

    def test_campus_only_transfer_leaves_the_sla_deadline_untouched(self):
        due_at = timezone.now() + timedelta(hours=6)
        incident = self.make_incident(sla_due_at=due_at)

        self.transfer(
            incident,
            department_id=self.department.pk,
            campus_id=self.other_campus.pk,
            reason="Wrong campus.",
        )

        incident.refresh_from_db()
        self.assertEqual(incident.sla_due_at, due_at)
        self.assertEqual(incident.sla_escalation_episode, 2)
        self.assertIsNotNone(incident.unpicked_since)

    # --- Concurrency and rollback -----------------------------------------

    def test_concurrent_transfer_rejects_the_stale_write(self):
        incident = self.make_incident()
        stale = Incident.objects.get(pk=incident.pk)
        Incident.objects.filter(pk=incident.pk).update(
            department=self.other_department
        )

        with mock.patch(
            "ismp.ticket_transfer.find_ticket",
            return_value=(KIND_INCIDENT, stale),
        ):
            response = self.transfer(incident, **self.incident_payload())

        self.assertEqual(response.status_code, 409)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)
        self.assertFalse(Notification.objects.exists())

    def test_failure_rolls_back_every_change(self):
        incident = self.make_incident(assigned_to=self.technician)
        SuggestedResolver.objects.create(
            incident=incident,
            resolver=self.technician,
        )

        with mock.patch(
            "ismp.ticket_transfer.record_audit",
            side_effect=RuntimeError("audit failed"),
        ):
            with self.assertRaises(RuntimeError):
                self.transfer(incident, **self.incident_payload())

        incident.refresh_from_db()
        self.assertEqual(incident.department, self.department)
        self.assertEqual(incident.category, self.category)
        self.assertEqual(incident.assigned_to, self.technician)
        self.assertTrue(
            SuggestedResolver.objects.filter(incident=incident).exists()
        )
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(TicketAuditEntry.objects.count(), 0)
