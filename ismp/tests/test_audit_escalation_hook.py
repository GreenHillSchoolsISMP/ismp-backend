from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Subcategory,
    TicketAuditEntry,
)


class EscalationAuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        department = Department.objects.create(name="Facilities")
        campus = Campus.objects.create(name="Kibuli")
        category = Category.objects.create(
            department=department, name="Electrical"
        )
        subcategory = Subcategory.objects.create(
            category=category, name="Lighting", priority="P3", sla="24 hours"
        )
        cls.incident = Incident.objects.create(
            department=department,
            category=category,
            subcategory=subcategory,
            campus=campus,
            title="Broken light",
            location="Block A",
            description="The light is out.",
            priority="P3",
            sla="24 hours",
            ticket_number="INC-20261110-8001",
        )

    def escalation_entries(self):
        return TicketAuditEntry.objects.filter(
            incident=self.incident,
            action=TicketAuditEntry.ACTION_SLA_ESCALATED,
        )

    def test_new_escalation_event_is_audited(self):
        IncidentSlaEscalation.objects.create(
            incident=self.incident,
            episode=1,
            event_type=IncidentSlaEscalation.EVENT_BREACHED,
        )
        entry = self.escalation_entries().get()
        self.assertIsNone(entry.actor)
        self.assertEqual(entry.ticket_number, "INC-20261110-8001")
        self.assertEqual(entry.field, "sla_escalation")
        self.assertEqual(entry.new_value, "Breached")
        self.assertIn("BREACHED", entry.reason)

    def test_existing_event_is_not_audited_twice(self):
        values = {
            "incident": self.incident,
            "episode": 1,
            "event_type": IncidentSlaEscalation.EVENT_AT_RISK,
            "tier": 0,
            "unpicked_episode": 1,
        }
        IncidentSlaEscalation.objects.get_or_create(**values)
        IncidentSlaEscalation.objects.get_or_create(**values)
        self.assertEqual(self.escalation_entries().count(), 1)

    def test_evaluator_audits_a_breach(self):
        Incident.objects.filter(pk=self.incident.pk).update(
            sla_due_at=timezone.now() - timedelta(hours=1)
        )
        call_command("check_sla_escalations", stdout=StringIO())
        self.assertTrue(self.escalation_entries().exists())