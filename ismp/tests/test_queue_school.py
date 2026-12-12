from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from ismp.campus_queue import ROLE_OFFICER
from ismp.models import Campus, Department, School, ServiceRequest, UserProfile

User = get_user_model()
QUEUE_URL = "/api/v1/technician/queue/"


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


def find_item(data, number):
    """Walk a JSON answer and return the dict that carries this ticket number."""
    if isinstance(data, dict):
        if data.get("ticket_number") == number:
            return data
        for value in data.values():
            found = find_item(value, number)
            if found is not None:
                return found
    elif isinstance(data, list):
        for value in data:
            found = find_item(value, number)
            if found is not None:
                return found
    return None


class QueueSchoolTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.school = School.objects.create(
            campus=cls.campus, name="Greenhill Nursery School"
        )
        cls.requester = make_user("requester", "Staff")
        cls.officer = make_user("officer", ROLE_OFFICER, cls.campus, cls.department)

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

    def queue_item(self, ticket):
        self.client.force_authenticate(self.officer)
        response = self.client.get(QUEUE_URL)
        self.assertEqual(response.status_code, 200)
        item = find_item(response.json(), ticket.ticketNumber)
        self.assertIsNotNone(item, "the ticket is not in the queue answer")
        return item

    def test_a_service_request_carries_its_school(self):
        ticket = self.make_service(school=self.school)
        item = self.queue_item(ticket)
        self.assertEqual(item["school"], "Greenhill Nursery School")
        self.assertEqual(item["school_id"], self.school.pk)
        self.assertEqual(item["campus"], "Kibuli")

    def test_a_service_request_without_a_school_says_so_plainly(self):
        ticket = self.make_service()
        item = self.queue_item(ticket)
        self.assertEqual(item["school"], "")
        self.assertIsNone(item["school_id"])


class QueueSchoolIncidentTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        from ismp.models import Category, Subcategory

        cls.department = Department.objects.create(name="Facilities")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.school = School.objects.create(
            campus=cls.campus, name="Greenhill Primary School"
        )
        cls.category = Category.objects.create(
            department=cls.department, name="Electrical"
        )
        cls.subcategory = Subcategory.objects.create(
            category=cls.category, name="Lighting", priority="P3", sla="24 hours"
        )
        cls.requester = make_user("requester", "Staff")
        cls.officer = make_user("officer", ROLE_OFFICER, cls.campus, cls.department)

    def make_incident(self, number, **overrides):
        from ismp.models import Incident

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
            ticket_number=number,
        )
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def queue_item(self, number):
        self.client.force_authenticate(self.officer)
        response = self.client.get(QUEUE_URL)
        self.assertEqual(response.status_code, 200)
        item = find_item(response.json(), number)
        self.assertIsNotNone(item, "the incident is not in the queue answer")
        return item

    def test_an_incident_carries_its_school(self):
        self.make_incident("INC-TEST-0001", school=self.school)
        item = self.queue_item("INC-TEST-0001")
        self.assertEqual(item["school"], "Greenhill Primary School")
        self.assertEqual(item["school_id"], self.school.pk)

    def test_an_incident_without_a_school_says_so_plainly(self):
        self.make_incident("INC-TEST-0002")
        item = self.queue_item("INC-TEST-0002")
        self.assertEqual(item["school"], "")
        self.assertIsNone(item["school_id"])
