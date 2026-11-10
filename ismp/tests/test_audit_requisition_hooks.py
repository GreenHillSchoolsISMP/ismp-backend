from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    PurchaseRequisition,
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


class RequisitionAuditTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.campus = Campus.objects.create(name="Kibuli")
        category = Category.objects.create(
            department=cls.department, name="Electrical"
        )
        subcategory = Subcategory.objects.create(
            category=category, name="Lighting", priority="P3", sla="24 hours"
        )
        # Already on hold, so raising a requisition does not change status.
        cls.incident = Incident.objects.create(
            department=cls.department,
            category=category,
            subcategory=subcategory,
            campus=cls.campus,
            title="Broken light",
            location="Block A",
            description="The light is out.",
            priority="P3",
            sla="24 hours",
            ticket_number="INC-20261110-7001",
            status="PENDING_PARTS",
        )
        cls.officer = make_user(
            "req.officer", "Campus Action Officer",
            cls.campus, cls.department,
        )
        cls.supervisor = make_user(
            "req.supervisor", "Department Supervisor",
            cls.campus, cls.department,
        )

    def make_requisition(self):
        return PurchaseRequisition.objects.create(
            incident=self.incident,
            campus=self.campus,
            department=self.department,
            requested_by=self.officer,
            item="Light bulb",
            quantity=2,
            estimated_cost=Decimal("15.50"),
            justification="Needed to replace broken bulbs",
        )

    def decide(self, requisition, payload):
        self.client.force_authenticate(self.supervisor)
        return self.client.post(
            reverse("requisition-decision", args=[requisition.pk]),
            payload,
            format="json",
        )

    def test_raising_a_requisition_is_audited(self):
        self.client.force_authenticate(self.officer)
        response = self.client.post(
            reverse(
                "technician-ticket-requisitions",
                args=[self.incident.ticket_number],
            ),
            {
                "item": "Light bulb",
                "quantity": 2,
                "estimated_cost": "15.50",
                "justification": "Needed to replace broken bulbs",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        entry = TicketAuditEntry.objects.get(
            incident=self.incident,
            action=TicketAuditEntry.ACTION_REQUISITION_RAISED,
        )
        self.assertEqual(entry.actor, self.officer)
        self.assertEqual(entry.actor_role, "Campus Action Officer")
        self.assertEqual(entry.ticket_number, "INC-20261110-7001")
        self.assertIn("Light bulb", entry.new_value)
        self.assertEqual(entry.reason, "Needed to replace broken bulbs")

    def test_rejecting_a_requisition_is_audited(self):
        requisition = self.make_requisition()
        response = self.decide(
            requisition, {"action": "REJECT", "reason": "Too expensive"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        entry = TicketAuditEntry.objects.get(
            incident=self.incident,
            action=TicketAuditEntry.ACTION_REQUISITION_REJECTED,
        )
        self.assertEqual(entry.actor, self.supervisor)
        self.assertEqual(entry.old_value, "PENDING_APPROVAL")
        self.assertEqual(entry.new_value, "REJECTED")
        self.assertEqual(entry.reason, "Too expensive")

    def test_approving_a_requisition_is_audited(self):
        requisition = self.make_requisition()
        with mock.patch(
            "ismp.requisitions.configured_approval_limit",
            return_value=Decimal("1000.00"),
        ):
            response = self.decide(requisition, {"action": "APPROVE"})
        self.assertEqual(response.status_code, 200, response.content)
        entry = TicketAuditEntry.objects.get(
            incident=self.incident,
            action=TicketAuditEntry.ACTION_REQUISITION_APPROVED,
        )
        self.assertEqual(entry.actor, self.supervisor)
        self.assertEqual(entry.new_value, "APPROVED")

    def test_blocked_decision_writes_no_audit_entry(self):
        # With no approval limit configured, approving is refused (409).
        requisition = self.make_requisition()
        response = self.decide(requisition, {"action": "APPROVE"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(TicketAuditEntry.objects.count(), 0)