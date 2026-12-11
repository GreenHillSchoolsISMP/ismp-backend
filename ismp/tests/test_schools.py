from django.test import TestCase
from rest_framework.test import APIClient

from ismp.models import Campus, School
from ismp.schools import school_errors


class CampusSchoolTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.kibuli = Campus.objects.create(name="Test Kibuli")
        self.buwaate = Campus.objects.create(name="Test Buwaate")
        self.nursery = School.objects.create(campus=self.kibuli, name="Nursery")
        self.primary = School.objects.create(campus=self.kibuli, name="Primary")
        School.objects.create(campus=self.kibuli, name="Old", is_active=False)
        self.other = School.objects.create(campus=self.buwaate, name="Primary B")

    def url(self, campus):
        return f"/api/v1/campuses/{campus.pk}/schools/"

    def test_lists_only_that_campuss_active_schools(self):
        response = self.client.get(self.url(self.kibuli))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([s["name"] for s in response.json()], ["Nursery", "Primary"])

    def test_other_campus_gets_its_own_schools(self):
        response = self.client.get(self.url(self.buwaate))
        self.assertEqual([s["name"] for s in response.json()], ["Primary B"])

    def test_unknown_campus_is_404(self):
        response = self.client.get("/api/v1/campuses/999999/schools/")
        self.assertEqual(response.status_code, 404)

    def test_school_must_match_campus(self):
        self.assertEqual(school_errors(self.kibuli, self.nursery), {})
        self.assertEqual(school_errors(self.kibuli, None), {})
        self.assertIn("school", school_errors(self.buwaate, self.nursery))
        self.assertIn("school", school_errors(None, self.nursery))


class SchoolFieldTests(TestCase):
    def test_both_forms_carry_the_school(self):
        from ismp.serializers import IncidentSerializer, TicketSerializer

        for serializer in (IncidentSerializer, TicketSerializer):
            fields = serializer().fields
            self.assertIn("school", fields)
            self.assertIn("school_name", fields)
            self.assertFalse(fields["school"].required)


class SchoolValidationTests(TestCase):
    def test_mismatched_school_is_rejected_on_both_forms(self):
        from rest_framework.exceptions import ValidationError

        from ismp.serializers import IncidentSerializer, TicketSerializer

        campus_a = Campus.objects.create(name="Campus A")
        campus_b = Campus.objects.create(name="Campus B")
        school = School.objects.create(campus=campus_a, name="School A")
        for serializer in (IncidentSerializer, TicketSerializer):
            with self.assertRaises(ValidationError) as caught:
                serializer().validate({"campus": campus_b, "school": school})
            self.assertIn("school", caught.exception.detail)
