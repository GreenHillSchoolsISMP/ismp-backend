from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ResolverAvailability,
    ServiceRequest,
    Subcategory,
    SuggestedResolver,
)

User = get_user_model()


class ResolverAvailabilityModelTests(TestCase):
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
        cls.officer = User.objects.create_user("officer", password="pass12345")
        cls.other = User.objects.create_user("other", password="pass12345")
        cls.incident = Incident.objects.create(
            department=cls.department,
            category=cls.category,
            subcategory=cls.subcategory,
            campus=cls.campus,
            title="Broken light",
            location="Block A",
            description="The light is out.",
            priority="P3",
            sla="24 hours",
            ticket_number="INC-TEST-0001",
        )
        cls.service = ServiceRequest.objects.create(
            ticket_type="SERVICE",
            status="OPEN",
            department=cls.department,
            campus=cls.campus,
            category="Electrical",
            title="Fit a socket",
            description="Please fit a socket.",
            reportedBy="someone",
        )

    def test_an_officer_is_available_with_no_cap_by_default(self):
        availability = ResolverAvailability.objects.create(user=self.officer)

        self.assertTrue(availability.is_available)
        self.assertIsNone(availability.ticket_cap)

    def test_an_officer_without_a_row_has_no_availability_record(self):
        self.assertFalse(
            ResolverAvailability.objects.filter(user=self.officer).exists()
        )

    def test_the_cap_must_be_at_least_one(self):
        availability = ResolverAvailability(user=self.officer, ticket_cap=0)

        with self.assertRaises(ValidationError) as ctx:
            availability.full_clean()

        self.assertIn("ticket_cap", ctx.exception.message_dict)

    def test_there_is_one_row_per_officer(self):
        ResolverAvailability.objects.create(user=self.officer)

        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                ResolverAvailability.objects.create(user=self.officer)

    def test_a_suggestion_links_exactly_one_ticket(self):
        SuggestedResolver.objects.create(
            incident=self.incident, resolver=self.officer
        )
        SuggestedResolver.objects.create(
            service_request=self.service, resolver=self.officer
        )

        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                SuggestedResolver.objects.create(resolver=self.officer)

        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                SuggestedResolver.objects.create(
                    incident=self.incident,
                    service_request=self.service,
                    resolver=self.other,
                )

    def test_an_officer_is_suggested_once_per_ticket(self):
        SuggestedResolver.objects.create(
            incident=self.incident, resolver=self.officer
        )

        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                SuggestedResolver.objects.create(
                    incident=self.incident, resolver=self.officer
                )

        SuggestedResolver.objects.create(
            incident=self.incident, resolver=self.other
        )
        self.assertEqual(self.incident.suggested_resolvers.count(), 2)