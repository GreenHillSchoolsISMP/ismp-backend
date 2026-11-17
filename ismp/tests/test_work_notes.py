from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.urls import reverse
from rest_framework.test import APITestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Notification,
    ServiceRequest,
    Subcategory,
    UserProfile,
    WorkNote,
)

User = get_user_model()

OFFICER_ROLE = "Campus Action Officer"


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class WorkNoteTests(APITestCase):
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
            "officer", OFFICER_ROLE, cls.campus, cls.department
        )
        cls.other_campus_officer = make_user(
            "officer2", OFFICER_ROLE, cls.other_campus, cls.department
        )

    def setUp(self):
        self.client.force_authenticate(self.officer)

    def make_incident(self, **overrides):
        fields ={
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

    def url(self, ticket_number):
        return reverse("technician-ticket-notes", args=[ticket_number])

    def post_note(self, ticket_number, **payload):
        return self.client.post(
            self.url(ticket_number), payload, format="json"
        )

    def get_notes(self, ticket_number):
        return self.client.get(self.url(ticket_number))

    # --- adding notes -------------------------------------------------

    def test_officer_adds_note_to_incident(self):
        incident = self.make_incident()
        response = self.post_note(incident.ticket_number, body="Part ordered.")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["body"], "Part ordered.")
        self.assertEqual(response.data["author_id"], self.officer.id)
        self.assertTrue(response.data["author_name"])
        note = WorkNote.objects.get()
        self.assertEqual(note.incident, incident)
        self.assertIsNone(note.service_request)
        self.assertEqual(note.author, self.officer)

    def test_officer_adds_note_to_service_request(self):
        ticket = self.make_service()
        response = self.post_note(ticket.ticketNumber, body="Socket in stock.")
        self.assertEqual(response.status_code, 201)
        note = WorkNote.objects.get()
        self.assertEqual(note.service_request, ticket)
        self.assertIsNone(note.incident)

    def test_author_comes_from_login_not_request_body(self):
        incident = self.make_incident()
        response = self.post_note(
            incident.ticket_number,
            body="Checked the wiring.",
            author=self.other_campus_officer.id,
            author_id=self.other_campus_officer.id,
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(WorkNote.objects.get().author, self.officer)

    def test_blank_or_missing_note_is_rejected(self):
        incident = self.make_incident()
        for payload in ({}, {"body": ""}, {"body": "   "}):
            response = self.post_note(incident.ticket_number, **payload)
            self.assertEqual(response.status_code, 400)
            self.assertIn("body", response.data)
        self.assertEqual(WorkNote.objects.count(), 0)

    def test_note_length_limit(self):
        incident = self.make_incident()
        too_long = self.post_note(incident.ticket_number, body="x" * 5001)
        self.assertEqual(too_long.status_code, 400)
        at_limit = self.post_note(incident.ticket_number, body="x" * 5000)
        self.assertEqual(at_limit.status_code, 201)

    def test_adding_a_note_does_not_notify_the_requester(self):
        incident = self.make_incident()
        before = Notification.objects.filter(user=self.requester).count()
        self.post_note(incident.ticket_number, body="Internal detail.")
        after = Notification.objects.filter(user=self.requester).count()
        self.assertEqual(before, after)

    # --- listing notes ------------------------------------------------

    def test_list_returns_oldest_first_and_only_this_tickets_notes(self):
        incident = self.make_incident()
        other = self.make_incident(ticket_number="INC-20261024-0002")
        self.post_note(incident.ticket_number, body="first")
        self.post_note(incident.ticket_number, body="second")
        self.post_note(other.ticket_number, body="elsewhere")
        response = self.get_notes(incident.ticket_number)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([n["body"] for n in response.data], ["first", "second"])

    def test_empty_list_for_ticket_without_notes(self):
        incident = self.make_incident()
        response = self.get_notes(incident.ticket_number)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

    # --- scope and permissions ----------------------------------------

    def test_ticket_outside_officers_campus_is_404(self):
        incident = self.make_incident(campus=self.other_campus)
        self.assertEqual(self.get_notes(incident.ticket_number).status_code, 404)
        response = self.post_note(incident.ticket_number, body="Sneaky.")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(WorkNote.objects.count(), 0)

    def test_unknown_ticket_is_404(self):
        self.assertEqual(self.get_notes("INC-00000000-0000").status_code, 404)
        response = self.post_note("INC-00000000-0000", body="Nothing here.")
        self.assertEqual(response.status_code, 404)

    def test_requester_cannot_read_or_write_notes(self):
        incident = self.make_incident()
        self.post_note(incident.ticket_number, body="Staff only.")
        self.client.force_authenticate(self.requester)
        self.assertEqual(self.get_notes(incident.ticket_number).status_code, 403)
        response = self.post_note(incident.ticket_number, body="Let me in.")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(WorkNote.objects.count(), 1)

    def test_anonymous_user_is_rejected(self):
        incident = self.make_incident()
        self.client.force_authenticate(None)
        response = self.get_notes(incident.ticket_number)
        self.assertIn(response.status_code, (401, 403))

    def test_administrator_can_read_but_not_add(self):
        incident = self.make_incident()
        self.post_note(incident.ticket_number, body="Team note.")
        user = make_user("admin", "Administrator", None, None)
        self.client.force_authenticate(user)
        read = self.get_notes(incident.ticket_number)
        self.assertEqual(read.status_code, 200)
        self.assertEqual(len(read.data), 1)
        write = self.post_note(incident.ticket_number, body="Nope.")
        self.assertEqual(write.status_code, 403)
        self.assertEqual(WorkNote.objects.count(), 1)

    def test_supervisors_and_heads_can_add_notes(self):
        incident = self.make_incident()
        cases = [
            ("supervisor", "Department Supervisor", self.campus, self.department),
            ("head", "Department Head", None, self.department),
        ]
        for username, role, campus, department in cases:
            with self.subTest(role=role):
                user = make_user(username, role, campus, department)
                self.client.force_authenticate(user)
                write = self.post_note(
                    incident.ticket_number, body=f"Note from {username}."
                )
                self.assertEqual(write.status_code, 201)
        self.assertEqual(WorkNote.objects.count(), 2)

    def test_officer_in_other_department_gets_404(self):
        incident = self.make_incident()
        outsider = make_user(
            "ict_officer", OFFICER_ROLE, self.campus, self.other_department
        )
        self.client.force_authenticate(outsider)
        self.assertEqual(self.get_notes(incident.ticket_number).status_code, 404)
        self.assertEqual(
            self.post_note(incident.ticket_number, body="x").status_code, 404
        )

    def test_requester_endpoints_never_contain_work_note_text(self):
        incident = self.make_incident()
        service = self.make_service()
        markers = ["WN-SECRET-INCIDENT-7f3a", "WN-SECRET-SERVICE-9c1d"]
        self.post_note(incident.ticket_number, body=markers[0])
        self.post_note(service.ticketNumber, body=markers[1])
        self.assertEqual(WorkNote.objects.count(), 2)

        requester_urls = [
            reverse("incident-history"),
            reverse("track-ticket", args=[incident.ticket_number]),
            reverse("track-ticket", args=[service.ticketNumber]),
            reverse("service-request-details", args=[service.ticketNumber]),
            reverse("service-request-history"),
            reverse(
                "service-request-history-details", args=[service.ticketNumber]
            ),
            reverse("my-ticket-list"),
            reverse("notification-list"),
        ]
        # incident_details is IsAdminUser (is_staff), so requesters get 403.
        # It still serializes the whole Incident, so check it as staff.
        staff = make_user("staff_admin", "Administrator")
        staff.is_staff = True
        staff.save()
        cases = [(self.requester, url) for url in requester_urls]
        cases.append(
            (staff, reverse("incident-details", args=[incident.ticket_number]))
        )

        for user, url in cases:
            with self.subTest(url=url):
                self.client.force_authenticate(user)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                body = response.content.decode()
                for marker in markers:
                    self.assertNotIn(marker, body)
                self.assertNotIn("work_notes", body)

    # Database rule 
    def test_database_rejects_note_attached_to_both_ticket_types(self):
        incident = self.make_incident()
        service = self.make_service()
        with self.assertRaises(IntegrityError), transaction.atomic():
            WorkNote.objects.create(
                incident=incident, service_request=service, body="Both."
            )

    def test_database_rejects_note_attached_to_no_ticket(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            WorkNote.objects.create(body="Orphan.")