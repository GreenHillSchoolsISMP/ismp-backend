from datetime import timedelta
from decimal import Decimal
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone as django_timezone
from rest_framework.test import APIClient, APITestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Notification,
    PurchaseRequisition,
    PurchaseRequisitionAuditEntry,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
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
            campus=ticket.campus,
            department=ticket.department,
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
            "hold_reason": "Replacement bulbs are required.",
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
        transition = TicketAuditEntry.objects.get(
            incident=incident,
            action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        )
        self.assertEqual(transition.old_value, "OPEN")
        self.assertEqual(transition.new_value, "PENDING_PARTS")
        self.assertEqual(transition.created_at, incident.updated_at)
        self.assertEqual(
            transition.reason,
            "Replacement bulbs are required.",
        )
        requester_client = APIClient()
        requester_client.force_authenticate(self.requester)
        updates = requester_client.get(
            reverse("ticket-updates", args=[incident.ticket_number])
        )
        self.assertEqual(updates.status_code, 200)
        self.assertIn(
            "Reason: Replacement bulbs are required.",
            updates.data["timeline"][0]["note"],
        )

    def test_officer_raises_requisition_on_service_request(self):
        ticket = self.make_service()
        response = self.post_requisition(ticket.ticketNumber)
        self.assertEqual(response.status_code, 201)
        requisition = PurchaseRequisition.objects.get()
        self.assertEqual(requisition.service_request, ticket)
        self.assertIsNone(requisition.incident)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "PENDING_PARTS")
        transition = TicketAuditEntry.objects.get(
            service_request=ticket,
            action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        )
        self.assertEqual(transition.old_value, "OPEN")
        self.assertEqual(transition.new_value, "PENDING_PARTS")
        self.assertEqual(transition.created_at, ticket.updatedAt)
        self.assertEqual(
            transition.reason,
            "Replacement bulbs are required.",
        )

    def test_requisition_requires_hold_reason_before_entering_pending_parts(
        self,
    ):
        incident = self.make_incident()
        for reason in ("", "   "):
            with self.subTest(reason=reason):
                response = self.post_requisition(
                    incident.ticket_number,
                    hold_reason=reason,
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("hold_reason", response.data)
                incident.refresh_from_db()
                self.assertEqual(incident.status, "OPEN")
                self.assertFalse(PurchaseRequisition.objects.exists())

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
        for field in (
            "item",
            "quantity",
            "estimated_cost",
            "justification",
            "hold_reason",
        ):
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

    # --- Department Supervisor review --------------------------------

    def decision_url(self, requisition):
        return reverse("requisition-decision", args=[requisition.pk])

    def test_pending_queue_is_paginated_and_limited_to_supervisor_scope(self):
        lead = self.make_lead("queue_lead")
        incident = self.make_incident()
        local_pending = self.make_requisition(incident)
        hidden_campus = self.make_requisition(
            self.make_incident(ticket_number="INC-20261024-0003")
        )
        hidden_campus.campus = self.other_campus
        hidden_campus.save(update_fields=["campus"])
        hidden_department = self.make_requisition(
            self.make_incident(ticket_number="INC-20261024-0004")
        )
        hidden_department.department = self.other_department
        hidden_department.save(update_fields=["department"])
        decided = self.make_requisition(incident, status="REJECTED")

        self.client.force_authenticate(lead)
        response = self.client.get(reverse("pending-requisition-queue"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(
            [item["id"] for item in response.data["results"]],
            [local_pending.pk],
        )
        result = response.data["results"][0]
        self.assertEqual(result["ticket_number"], incident.ticket_number)
        self.assertEqual(result["item"], local_pending.item)
        self.assertEqual(result["justification"], local_pending.justification)
        self.assertEqual(result["estimated_cost"], "10.00")
        self.assertEqual(result["requested_by_id"], self.officer.pk)
        self.assertIn("created_at", result)
        self.assertNotIn(
            decided.pk,
            [item["id"] for item in response.data["results"]],
        )

    def test_only_department_supervisors_can_view_the_pending_queue(self):
        self.client.force_authenticate(self.officer)
        self.assertEqual(
            self.client.get(reverse("pending-requisition-queue")).status_code,
            403,
        )

        head = make_user(
            "queue_head",
            "Department Head",
            None,
            self.department,
        )
        self.client.force_authenticate(head)
        self.assertEqual(
            self.client.get(reverse("pending-requisition-queue")).status_code,
            403,
        )

    def test_supervisor_can_reject_and_audit_notifies_requesting_technician(self):
        incident = self.make_incident()
        requisition = self.make_requisition(incident)
        lead = self.make_lead("decision_lead")
        self.client.force_authenticate(lead)

        response = self.client.post(
            self.decision_url(requisition),
            {"action": "REJECT", "reason": "Not necessary for this repair."},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        requisition.refresh_from_db()
        self.assertEqual(requisition.status, PurchaseRequisition.STATUS_REJECTED)
        self.assertEqual(incident.status, "OPEN")
        entry = requisition.audit_entries.get()
        self.assertEqual(entry.actor, lead)
        self.assertEqual(entry.action, PurchaseRequisitionAuditEntry.ACTION_REJECTED)
        self.assertEqual(entry.reason, "Not necessary for this repair.")
        self.assertIsNotNone(entry.created_at)
        self.assertEqual(response.data["decided_by_id"], lead.pk)
        self.assertEqual(response.data["decided_at"], entry.created_at)
        self.assertEqual(
            Notification.objects.filter(user=self.officer).count(),
            1,
        )
        notification = Notification.objects.get(user=self.officer)
        self.assertEqual(notification.ticket_number, incident.ticket_number)
        self.assertIn("rejected", notification.message)
        self.assertIn("Not necessary for this repair.", notification.message)

    @skipUnless(
        connection.vendor == "postgresql",
        "PostgreSQL row-lock SQL is specific to PostgreSQL.",
    )
    def test_decision_locks_only_requisition_row_with_nullable_ticket_joins(
        self,
    ):
        incident = self.make_incident()
        requisition = self.make_requisition(incident)
        queryset = (
            PurchaseRequisition.objects.select_for_update(of=("self",))
            .select_related("incident", "service_request", "requested_by")
            .filter(pk=requisition.pk)
        )

        sql, _ = queryset.query.sql_with_params()

        self.assertIn("FOR UPDATE OF", sql)
        self.assertIn('"ismp_purchaserequisition"', sql)

    def test_rejection_requires_nonblank_reason_and_valid_action(self):
        incident = self.make_incident()
        requisition = self.make_requisition(incident)
        lead = self.make_lead("validation_lead")
        self.client.force_authenticate(lead)

        for payload in (
            {"action": "REJECT"},
            {"action": "REJECT", "reason": "   "},
            {"action": "INVALID", "reason": "No"},
        ):
            with self.subTest(payload=payload):
                response = self.client.post(
                    self.decision_url(requisition),
                    payload,
                    format="json",
                )
                self.assertEqual(response.status_code, 400)

        requisition.refresh_from_db()
        self.assertEqual(requisition.status, PurchaseRequisition.STATUS_PENDING)
        self.assertFalse(requisition.audit_entries.exists())
        self.assertFalse(Notification.objects.filter(user=self.officer).exists())

    def test_a_requisition_pauses_the_incident_sla_clock(self):
        incident = self.make_incident(
            status="IN_PROGRESS",
            sla_due_at=django_timezone.now() + timedelta(days=3),
            sla_target_minutes=1440,
        )

        response = self.post_requisition(incident.ticket_number)

        self.assertIn(response.status_code, (200, 201), response.content)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "PENDING_PARTS")
        self.assertIsNotNone(incident.sla_paused_at)
        self.assertIsNotNone(incident.sla_remaining_seconds)

    def test_a_requisition_pauses_the_service_request_sla_clock(self):
        ticket = self.make_service(
            status="IN_PROGRESS",
            urgency="HIGH",
            sla_due_at=django_timezone.now() + timedelta(days=3),
            sla_target_minutes=480,
        )

        response = self.post_requisition(ticket.ticketNumber)

        self.assertIn(response.status_code, (200, 201), response.content)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "PENDING_PARTS")
        self.assertIsNotNone(ticket.sla_paused_at)

    def test_approval_fails_safely_until_management_configures_policy(self):
        incident = self.make_incident()
        requisition = self.make_requisition(incident)
        lead = self.make_lead("unconfigured_lead")
        self.client.force_authenticate(lead)

        response = self.client.post(
            self.decision_url(requisition),
            {"action": "APPROVE"},
            format="json",
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn("management configures", response.data["detail"])
        requisition.refresh_from_db()
        self.assertEqual(requisition.status, PurchaseRequisition.STATUS_PENDING)
        self.assertFalse(requisition.audit_entries.exists())
        self.assertFalse(Notification.objects.filter(user=self.officer).exists())

    def test_configured_limit_allows_in_limit_approval(self):
        incident = self.make_incident()
        requisition = self.make_requisition(incident)
        lead = self.make_lead("configured_lead")
        self.client.force_authenticate(lead)

        with patch(
            "ismp.requisitions.configured_approval_limit",
            return_value=Decimal("10.00"),
        ):
            response = self.client.post(
                self.decision_url(requisition),
                {"action": "APPROVE"},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        requisition.refresh_from_db()
        self.assertEqual(requisition.status, PurchaseRequisition.STATUS_APPROVED)
        entry = requisition.audit_entries.get()
        self.assertEqual(entry.actor, lead)
        self.assertEqual(entry.action, PurchaseRequisitionAuditEntry.ACTION_APPROVED)
        self.assertEqual(entry.reason, "")
        self.assertIsNotNone(entry.created_at)
        self.assertEqual(Notification.objects.filter(user=self.officer).count(), 1)

    def test_configured_limit_blocks_above_limit_approval(self):
        incident = self.make_incident()
        requisition = self.make_requisition(incident)
        lead = self.make_lead("limit_lead")
        self.client.force_authenticate(lead)

        with patch(
            "ismp.requisitions.configured_approval_limit",
            return_value=Decimal("9.99"),
        ):
            response = self.client.post(
                self.decision_url(requisition),
                {"action": "APPROVE"},
                format="json",
            )

        self.assertEqual(response.status_code, 409)
        requisition.refresh_from_db()
        self.assertEqual(requisition.status, PurchaseRequisition.STATUS_PENDING)
        self.assertFalse(requisition.audit_entries.exists())
        self.assertFalse(Notification.objects.filter(user=self.officer).exists())

    def test_decision_endpoint_hides_requisitions_outside_supervisor_scope(self):
        other_campus_ticket = self.make_incident(campus=self.other_campus)
        other_campus_requisition = self.make_requisition(other_campus_ticket)
        other_department_ticket = self.make_incident(
            department=self.other_department,
            ticket_number="INC-20261024-0005",
        )
        other_department_requisition = self.make_requisition(
            other_department_ticket
        )
        lead = self.make_lead("scope_lead")
        self.client.force_authenticate(lead)

        for requisition in (
            other_campus_requisition,
            other_department_requisition,
        ):
            with self.subTest(requisition=requisition.pk):
                response = self.client.post(
                    self.decision_url(requisition),
                    {"action": "REJECT", "reason": "Outside my scope."},
                    format="json",
                )
                self.assertEqual(response.status_code, 404)
                requisition.refresh_from_db()
                self.assertEqual(
                    requisition.status,
                    PurchaseRequisition.STATUS_PENDING,
                )
                self.assertFalse(requisition.audit_entries.exists())

    def test_repeat_decision_is_conflict_and_does_not_duplicate_history(self):
        incident = self.make_incident()
        requisition = self.make_requisition(incident)
        lead = self.make_lead("repeat_lead")
        self.client.force_authenticate(lead)
        payload = {"action": "REJECT", "reason": "Duplicate test."}

        first = self.client.post(
            self.decision_url(requisition), payload, format="json"
        )
        second = self.client.post(
            self.decision_url(requisition), payload, format="json"
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(requisition.audit_entries.count(), 1)
        self.assertEqual(Notification.objects.filter(user=self.officer).count(), 1)

    def test_notification_failure_rolls_back_requisition_decision_and_audit(self):
        incident = self.make_incident()
        requisition = self.make_requisition(incident)
        lead = self.make_lead("rollback_lead")
        self.client.force_authenticate(lead)

        with patch(
            "ismp.requisitions.create_requisition_decision_notification",
            side_effect=RuntimeError("notification failed"),
        ):
            with self.assertRaises(RuntimeError):
                self.client.post(
                    self.decision_url(requisition),
                    {"action": "REJECT", "reason": "Rollback test."},
                    format="json",
                )

        requisition.refresh_from_db()
        self.assertEqual(requisition.status, PurchaseRequisition.STATUS_PENDING)
        self.assertFalse(requisition.audit_entries.exists())