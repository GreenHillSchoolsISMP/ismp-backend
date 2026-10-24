from decimal import Decimal
from unittest.mock import patch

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
    PurchaseRequisition,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

User = get_user_model()

OFFICER_ROLE = "Campus Action Officer"


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class RequisitionTests(APITestCase):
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

    def setUp(self):
        self.client.force_authenticate(self.officer)

    def make_incident(self, **overrides):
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
            ticket_number="INC-20261024-0001",
        )
        fields.update(overrides)
        return Incident.objects.create(**fields)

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

    def make_requisition(self, ticket, status="PENDING_APPROVAL", item="Bulb"):
        owner = (
            {"incident": ticket}
            if isinstance(ticket, Incident)
            else {"service_request": ticket}
        )
        return PurchaseRequisition.objects.create(
            campus=self.campus,
            department=self.department,
            requested_by=self.officer,
            item=item,
            quantity=1,
            estimated_cost=Decimal("10.00"),
            justification="Needed.",
            status=status,
            **owner,
        )

    def payload(self, **overrides):
        data = {
            "item": "LED bulbs",
            "quantity": 6,
            "estimated_cost": "25000.50",
            "justification": "The old bulbs have failed.",
        }
        data.update(overrides)
        return data

    def url(self, ticket_number):
        return reverse("technician-ticket-requisitions", args=[ticket_number])

    def post_requisition(self, ticket_number, **overrides):
        return self.client.post(
            self.url(ticket_number), self.payload(**overrides), format="json"
        )

    def get_requisitions(self, ticket_number):
        return self.client.get(self.url(ticket_number))

    # --- raising a requisition ----------------------------------------

    def test_officer_raises_requisition_on_incident(self):
        incident = self.make_incident()
        response = self.post_requisition(incident.ticket_number)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["item"], "LED bulbs")
        self.assertEqual(response.data["quantity"], 6)
        self.assertEqual(response.data["estimated_cost"], "25000.50")
        self.assertEqual(response.data["status"], "PENDING_APPROVAL")
        self.assertEqual(response.data["status_label"], "Pending Approval")
        self.assertEqual(response.data["routed_to_role"], "Department Supervisor")
        self.assertEqual(response.data["ticket_status"], "PENDING_PARTS")
        self.assertEqual(response.data["requested_by_id"], self.officer.id)

        requisition = PurchaseRequisition.objects.get()
        self.assertEqual(requisition.incident, incident)
        self.assertIsNone(requisition.service_request)
        self.assertEqual(requisition.campus, self.campus)
        self.assertEqual(requisition.department, self.department)
        self.assertEqual(requisition.requested_by, self.officer)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "PENDING_PARTS")

    def test_officer_raises_requisition_on_service_request(self):
        ticket = self.make_service()
        response = self.post_requisition(ticket.ticketNumber)
        self.assertEqual(response.status_code, 201)
        requisition = PurchaseRequisition.objects.get()
        self.assertEqual(requisition.service_request, ticket)
        self.assertIsNone(requisition.incident)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "PENDING_PARTS")

    def test_requester_is_told_the_status_but_not_the_details(self):
        incident = self.make_incident()
        self.post_requisition(
            incident.ticket_number, item="SECRET-ITEM-4d2e"
        )
        note = Notification.objects.get(
            user=self.requester, ticket_number=incident.ticket_number
        )
        self.assertIn("Pending Parts", note.title)
        self.assertNotIn("SECRET-ITEM-4d2e", str(note.__dict__))

    def test_ticket_already_in_pending_parts_keeps_status_quietly(self):
        incident = self.make_incident(status="PENDING_PARTS")
        response = self.post_requisition(incident.ticket_number)
        self.assertEqual(response.status_code, 201)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "PENDING_PARTS")
        self.assertFalse(
            Notification.objects.filter(user=self.requester).exists()
        )

    def test_ticket_in_progress_moves_to_pending_parts(self):
        incident = self.make_incident(status="IN_PROGRESS")
        self.assertEqual(
            self.post_requisition(incident.ticket_number).status_code, 201
        )
        incident.refresh_from_db()
        self.assertEqual(incident.status, "PENDING_PARTS")

    # --- validation ---------------------------------------------------

    def test_invalid_payloads_are_rejected_and_change_nothing(self):
        incident = self.make_incident()
        cases = [
            ("item", {"item": ""}),
            ("item", {"item": "   "}),
            ("quantity", {"quantity": 0}),
            ("quantity", {"quantity": -2}),
            ("quantity", {"quantity": "many"}),
            ("estimated_cost", {"estimated_cost": 0}),
            ("estimated_cost", {"estimated_cost": "-5"}),
            ("estimated_cost", {"estimated_cost": "cheap"}),
            ("justification", {"justification": ""}),
            ("justification", {"justification": "   "}),
        ]
        for field, overrides in cases:
            with self.subTest(overrides=overrides):
                response = self.post_requisition(
                    incident.ticket_number, **overrides
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.data)
        for field in ("item", "quantity", "estimated_cost", "justification"):
            with self.subTest(missing=field):
                data = self.payload()
                del data[field]
                response = self.client.post(
                    self.url(incident.ticket_number), data, format="json"
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.data)
        self.assertEqual(PurchaseRequisition.objects.count(), 0)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")

    def test_client_cannot_set_status_or_requester(self):
        incident = self.make_incident()
        response = self.post_requisition(
            incident.ticket_number,
            status="APPROVED",
            requested_by=self.requester.id,
            requested_by_id=self.requester.id,
        )
        self.assertEqual(response.status_code, 201)
        requisition = PurchaseRequisition.objects.get()
        self.assertEqual(requisition.status, "PENDING_APPROVAL")
        self.assertEqual(requisition.requested_by, self.officer)

    # --- conflicts ----------------------------------------------------

    def test_blocked_ticket_statuses_return_409(self):
        closed = self.make_incident(status="CLOSED")
        resolved = self.make_incident(
            status="RESOLVED", ticket_number="INC-20261024-0002"
        )
        waiting = self.make_service(status="PENDING_APPROVAL")
        for number in (
            closed.ticket_number,
            resolved.ticket_number,
            waiting.ticketNumber,
        ):
            with self.subTest(ticket=number):
                response = self.post_requisition(number)
                self.assertEqual(response.status_code, 409)
        self.assertEqual(PurchaseRequisition.objects.count(), 0)

    def test_second_pending_requisition_is_refused(self):
        incident = self.make_incident()
        self.assertEqual(
            self.post_requisition(incident.ticket_number).status_code, 201
        )
        response = self.post_requisition(incident.ticket_number, item="Other")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(PurchaseRequisition.objects.count(), 1)

    def test_new_requisition_allowed_after_previous_was_decided(self):
        incident = self.make_incident(status="PENDING_PARTS")
        self.make_requisition(incident, status="REJECTED")
        response = self.post_requisition(incident.ticket_number)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(PurchaseRequisition.objects.count(), 2)

    def test_failure_rolls_back_status_change_and_requisition(self):
        incident = self.make_incident()
        with patch(
            "ismp.requisitions.notify_requester",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                self.post_requisition(incident.ticket_number)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")
        self.assertEqual(PurchaseRequisition.objects.count(), 0)

    # --- listing ------------------------------------------------------

    def test_list_is_newest_first_and_only_this_tickets(self):
        incident = self.make_incident()
        other = self.make_incident(ticket_number="INC-20261024-0002")
        self.make_requisition(incident, status="REJECTED", item="older")
        self.make_requisition(incident, item="newer")
        self.make_requisition(other, item="elsewhere")
        response = self.get_requisitions(incident.ticket_number)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([r["item"] for r in response.data], ["newer", "older"])

    def test_empty_list_for_ticket_without_requisitions(self):
        incident = self.make_incident()
        response = self.get_requisitions(incident.ticket_number)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

    # --- scope and permissions ----------------------------------------

    def test_ticket_outside_officers_campus_or_department_is_404(self):
        elsewhere = self.make_incident(campus=self.other_campus)
        other_dept = self.make_incident(
            department=self.other_department,
            ticket_number="INC-20261024-0002",
        )
        for number in (elsewhere.ticket_number, other_dept.ticket_number):
            with self.subTest(ticket=number):
                self.assertEqual(self.get_requisitions(number).status_code, 404)
                self.assertEqual(self.post_requisition(number).status_code, 404)
        self.assertEqual(PurchaseRequisition.objects.count(), 0)

    def test_unknown_ticket_is_404(self):
        self.assertEqual(
            self.get_requisitions("INC-00000000-0000").status_code, 404
        )
        self.assertEqual(
            self.post_requisition("INC-00000000-0000").status_code, 404
        )

    def test_requester_cannot_read_or_raise_requisitions(self):
        incident = self.make_incident()
        self.client.force_authenticate(self.requester)
        self.assertEqual(
            self.get_requisitions(incident.ticket_number).status_code, 403
        )
        self.assertEqual(
            self.post_requisition(incident.ticket_number).status_code, 403
        )
        self.assertEqual(PurchaseRequisition.objects.count(), 0)

    def test_anonymous_user_is_rejected(self):
        incident = self.make_incident()
        self.client.force_authenticate(None)
        response = self.get_requisitions(incident.ticket_number)
        self.assertIn(response.status_code, (401, 403))

    def test_other_queue_roles_can_read_but_not_raise(self):
        incident = self.make_incident()
        self.make_requisition(incident)
        cases = [
            ("supervisor", "Department Supervisor", self.campus, self.department),
            ("head", "Department Head", None, self.department),
            ("admin", "Administrator", None, None),
        ]
        for username, role, campus, department in cases:
            with self.subTest(role=role):
                user = make_user(username, role, campus, department)
                self.client.force_authenticate(user)
                read = self.get_requisitions(incident.ticket_number)
                self.assertEqual(read.status_code, 200)
                self.assertEqual(len(read.data), 1)
                write = self.post_requisition(incident.ticket_number)
                self.assertEqual(write.status_code, 403)
        self.assertEqual(PurchaseRequisition.objects.count(), 1)

    # --- hidden from requesters ---------------------------------------

    def test_requester_endpoints_never_contain_requisition_details(self):
        incident = self.make_incident()
        service = self.make_service()
        self.post_requisition(
            incident.ticket_number,
            item="RQ-SECRET-ITEM-1a2b",
            justification="RQ-SECRET-WHY-3c4d",
        )
        self.post_requisition(
            service.ticketNumber,
            item="RQ-SECRET-ITEM-5e6f",
            justification="RQ-SECRET-WHY-7a8b",
        )
        self.assertEqual(PurchaseRequisition.objects.count(), 2)
        markers = [
            "RQ-SECRET-ITEM-1a2b",
            "RQ-SECRET-WHY-3c4d",
            "RQ-SECRET-ITEM-5e6f",
            "RQ-SECRET-WHY-7a8b",
            "25000.50",
        ]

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
        # incident_details is IsAdminUser (is_staff), so check it as staff.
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
                self.assertNotIn("requisitions", body)

    # --- database rules -----------------------------------------------

    def test_database_rejects_requisition_on_both_ticket_types(self):
        incident = self.make_incident()
        service = self.make_service()
        with self.assertRaises(IntegrityError), transaction.atomic():
            PurchaseRequisition.objects.create(
                incident=incident,
                service_request=service,
                campus=self.campus,
                department=self.department,
                item="Both",
                quantity=1,
                estimated_cost=Decimal("1.00"),
                justification="x",
            )

    def test_database_rejects_requisition_on_no_ticket(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            PurchaseRequisition.objects.create(
                campus=self.campus,
                department=self.department,
                item="Orphan",
                quantity=1,
                estimated_cost=Decimal("1.00"),
                justification="x",
            )

    def test_database_allows_only_one_pending_requisition_per_ticket(self):
        incident = self.make_incident()
        service = self.make_service()
        self.make_requisition(incident)
        self.make_requisition(service)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_requisition(incident, item="Second")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_requisition(service, item="Second")
        # A decided requisition does not count as pending.
        self.make_requisition(incident, status="APPROVED", item="Done")


     # supervisor alerts or notifications
    def approval_alerts(self, user):
        return Notification.objects.filter(
            user=user, title__startswith="Approval needed"
        )

    def make_lead(self, username, **overrides):
        fields = dict(
            role="Department Supervisor",
            campus=self.campus,
            department=self.department,
        )
        fields.update(overrides)
        return make_user(username, **fields)

    def test_supervisors_in_scope_are_alerted(self):
        incident = self.make_incident()
        lead_one = self.make_lead("lead_one")
        lead_two = self.make_lead("lead_two")
        self.post_requisition(incident.ticket_number)
        for lead in (lead_one, lead_two):
            with self.subTest(user=lead.username):
                alerts = self.approval_alerts(lead)
                self.assertEqual(alerts.count(), 1)
                alert = alerts.get()
                self.assertEqual(alert.ticket_number, incident.ticket_number)
                self.assertIn(incident.ticket_number, alert.title)
                for text in ("LED bulbs", "6", "25,000.50", "officer"):
                    self.assertIn(text, alert.message)

    def test_service_request_requisition_alerts_supervisors_too(self):
        ticket = self.make_service()
        lead = self.make_lead("lead_one")
        self.post_requisition(ticket.ticketNumber)
        alert = self.approval_alerts(lead).get()
        self.assertEqual(alert.ticket_number, ticket.ticketNumber)

    def test_only_the_right_people_are_alerted(self):
        incident = self.make_incident()
        outsiders = [
            self.make_lead("lead_other_campus", campus=self.other_campus),
            self.make_lead(
                "lead_other_dept", department=self.other_department
            ),
            make_user("head", "Department Head", None, self.department),
            make_user("admin", "Administrator"),
            self.requester,
            self.officer,
        ]
        inactive = self.make_lead("lead_inactive")
        inactive.is_active = False
        inactive.save()
        self.make_lead("lead_one")
        self.post_requisition(incident.ticket_number)
        for user in outsiders + [inactive]:
            with self.subTest(user=user.username):
                self.assertEqual(self.approval_alerts(user).count(), 0)
        self.assertEqual(Notification.objects.filter(
            title__startswith="Approval needed").count(), 1)

    def test_supervisor_is_alerted_even_with_ticket_updates_switched_off(self):
        incident = self.make_incident()
        lead = self.make_lead("lead_one")
        lead.profile.notify_ticket_updates = False
        lead.profile.save()
        self.post_requisition(incident.ticket_number)
        self.assertEqual(self.approval_alerts(lead).count(), 1)

    def test_requisition_still_raised_when_no_supervisor_exists(self):
        incident = self.make_incident()
        response = self.post_requisition(incident.ticket_number)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            Notification.objects.filter(
                title__startswith="Approval needed"
            ).count(),
            0,
        )

    def test_refused_requisition_sends_no_alert(self):
        incident = self.make_incident()
        lead = self.make_lead("lead_one")
        self.post_requisition(incident.ticket_number)
        self.post_requisition(incident.ticket_number, item="Second")  # 409
        self.post_requisition(incident.ticket_number, quantity=0)  # 400
        self.assertEqual(self.approval_alerts(lead).count(), 1)

    def test_alert_failure_rolls_everything_back(self):
        incident = self.make_incident()
        lead = self.make_lead("lead_one")
        with patch(
            "ismp.requisitions.notify_supervisors",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                self.post_requisition(incident.ticket_number)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")
        self.assertEqual(PurchaseRequisition.objects.count(), 0)
        self.assertEqual(Notification.objects.filter(user=lead).count(), 0)

    def test_requester_never_sees_the_supervisor_alert(self):
        incident = self.make_incident()
        self.make_lead("lead_one")
        self.post_requisition(
            incident.ticket_number, item="ALERT-SECRET-ITEM-9z8y"
        )
        self.client.force_authenticate(self.requester)
        response = self.client.get(reverse("notification-list"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertNotIn("ALERT-SECRET-ITEM-9z8y", body)
        self.assertNotIn("Approval needed", body)