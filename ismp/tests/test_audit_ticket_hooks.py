from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from ismp.audit import record_field_edits
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Service,
    ServiceCategory,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)

User = get_user_model()


class TicketHookAuditTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.category = Category.objects.create(
            department=cls.department, name="Electrical"
        )
        cls.subcategory = Subcategory.objects.create(
            category=cls.category,
            name="Lighting",
            priority="P3",
            sla="24 hours",
        )
        service_category = ServiceCategory.objects.create(name="Repairs")
        cls.service = Service.objects.create(
            name="Electrical repair",
            description="Repair electrical equipment.",
            category=service_category,
            department=cls.department,
            approval_person="Supervisor",
            fulfilment_target="2 business days",
        )
        cls.user = User.objects.create_user("hook.user", password="x")
        UserProfile.objects.create(
            user=cls.user, role="Staff", full_name="Hook User"
        )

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
            "ticket_number": "INC-20261110-9001",
        }
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def test_incident_submission_records_creation(self):
        self.client.force_authenticate(self.user)
        response = self.client.post(
            reverse("incident-submit"),
            {
                "subcategory": self.subcategory.pk,
                "campus": self.campus.pk,
                "title": "Broken light",
                "location": "Block A",
                "description": "The light is out.",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        number = response.data["ticket_number"]
        incident = Incident.objects.get(ticket_number=number)
        entry = TicketAuditEntry.objects.get(
            incident=incident,
            action=TicketAuditEntry.ACTION_TICKET_CREATED,
        )
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.ticket_number, number)
        self.assertEqual(entry.new_value, number)
        self.assertTrue(
            TicketAuditEntry.objects.filter(
                incident=incident,
                action=TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED,
            ).exists()
        )

    def test_service_request_submission_records_creation(self):
        self.client.force_authenticate(self.user)
        response = self.client.post(
            reverse("create-service"),
            {
                "service": self.service.pk,
                "campus": self.campus.pk,
                "category": "Repairs",
                "title": "Repair a socket",
                "service_location": "Block A",
                "description": "The socket is broken.",
                "urgency": "MEDIUM",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        number = response.data["ticketNumber"]
        ticket = ServiceRequest.objects.get(ticketNumber=number)
        entry = TicketAuditEntry.objects.get(
            service_request=ticket,
            action=TicketAuditEntry.ACTION_TICKET_CREATED,
        )
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.new_value, number)

    def test_field_edits_log_only_fields_that_changed(self):
        incident = self.make_incident()
        previous = Incident.objects.get(pk=incident.pk)
        incident.priority = "P1"
        incident.title = "Flickering light"
        incident.save()

        record_field_edits(
            "incident",
            incident,
            self.user,
            previous,
            ["priority", "title", "location"],
            reason="Edited in the Django admin",
        )

        entries = TicketAuditEntry.objects.filter(
            incident=incident,
            action=TicketAuditEntry.ACTION_FIELD_EDITED,
        )
        self.assertEqual(entries.count(), 2)
        priority = entries.get(field="priority")
        self.assertEqual(priority.old_value, "P3")
        self.assertEqual(priority.new_value, "P1")
        self.assertEqual(priority.actor, self.user)
        self.assertEqual(priority.reason, "Edited in the Django admin")
        self.assertFalse(entries.filter(field="location").exists())

    def test_bin_delete_and_restore_are_audited(self):
        incident = self.make_incident(requester=self.user)
        self.client.force_authenticate(self.user)

        deleted = self.client.post(
            reverse(
                "ticket-bin-action",
                args=[incident.ticket_number, "delete"],
            )
        )
        self.assertEqual(deleted.status_code, 200, deleted.content)
        entry = TicketAuditEntry.objects.get(
            incident=incident,
            action=TicketAuditEntry.ACTION_TICKET_DELETED,
        )
        self.assertEqual(entry.old_value, "active")
        self.assertEqual(entry.new_value, "in bin")

        restored = self.client.post(
            reverse(
                "ticket-bin-action",
                args=[incident.ticket_number, "restore"],
            )
        )
        self.assertEqual(restored.status_code, 200, restored.content)
        self.assertTrue(
            TicketAuditEntry.objects.filter(
                incident=incident,
                action=TicketAuditEntry.ACTION_TICKET_RESTORED,
            ).exists()
        )

    def test_deleting_a_ticket_already_in_the_bin_is_not_logged_twice(self):
        incident = self.make_incident(requester=self.user)
        self.client.force_authenticate(self.user)
        url = reverse(
            "ticket-bin-action", args=[incident.ticket_number, "delete"]
        )
        self.client.post(url)
        self.client.post(url)
        self.assertEqual(
            TicketAuditEntry.objects.filter(
                incident=incident,
                action=TicketAuditEntry.ACTION_TICKET_DELETED,
            ).count(),
            1,
        )