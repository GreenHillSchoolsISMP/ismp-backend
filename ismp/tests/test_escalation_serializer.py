from django.contrib.auth import get_user_model
from django.test import TestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Subcategory,
    UserProfile,
)
from ismp.sla_escalations import SlaEscalationSerializer

User = get_user_model()


class EscalationSerializerOwnerTests(TestCase):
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
        incident = Incident.objects.create(
            department=cls.department,
            category=category,
            subcategory=subcategory,
            campus=cls.campus,
            title="Broken light",
            location="Block A",
            description="x",
            priority="P1",
            sla="2 hours",
            status="OPEN",
            ticket_number="INC-OWN-1",
        )
        cls.incident_id = incident.pk
        cls.event_id = IncidentSlaEscalation.objects.create(
            incident=incident,
            episode=incident.sla_escalation_episode,
            event_type=IncidentSlaEscalation.EVENT_UNPICKED,
        ).pk
        cls.owner = User.objects.create_user("owner", password="test-password")
        UserProfile.objects.create(
            user=cls.owner,
            role="Campus Action Officer",
            campus=cls.campus,
            department=cls.department,
        )

    def data(self):
        event = IncidentSlaEscalation.objects.get(pk=self.event_id)
        return SlaEscalationSerializer(event).data

    def test_names_the_department(self):
        self.assertEqual(self.data()["incident_department"], "Facilities")

    def test_a_ticket_nobody_owns_has_no_owner_name(self):
        self.assertEqual(self.data()["incident_assignee_name"], "")

    def test_the_owner_is_named_by_username_when_there_is_no_full_name(self):
        Incident.objects.filter(pk=self.incident_id).update(assigned_to=self.owner)
        self.assertEqual(self.data()["incident_assignee_name"], "owner")

    def test_the_owner_is_named_by_full_name_when_there_is_one(self):
        Incident.objects.filter(pk=self.incident_id).update(assigned_to=self.owner)
        UserProfile.objects.filter(user=self.owner).update(full_name="Ann Officer")
        self.assertEqual(self.data()["incident_assignee_name"], "Ann Officer")