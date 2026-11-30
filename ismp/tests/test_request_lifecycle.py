"""The delivery steps of a service request: approve or decline, provide, complete."""

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from ismp.models import (
    Campus,
    Department,
    Incident,
    Notification,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.request_stage import (
    APPROVED,
    COMPLETED,
    DECLINED,
    PENDING,
    PROVIDED,
    lifecycle_stage,
)

User = get_user_model()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class RequestLifecycleTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.other_department = Department.objects.create(name="ICT")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.requester = make_user("requester", "Staff")
        cls.officer = make_user(
            "officer", "Campus Action Officer", cls.campus, cls.department
        )
        cls.outsider = make_user(
            "outsider", "Campus Action Officer", cls.campus, cls.other_department
        )
        cls.plain_staff = make_user("plain", "Staff")

    def setUp(self):
        self.client.force_authenticate(self.officer)

    def make_request(self, **overrides):
        fields = {
            "ticket_type": "SERVICE",
            "status": "OPEN",
            "ticketNumber": "REQ-LIFE-0001",
            "requester": self.requester,
            "department": self.department,
            "campus": self.campus,
            "category": "Facilities",
            "title": "Chairs for a lesson",
            "description": "Twenty four chairs please.",
            "reportedBy": "requester",
            "assigned_to": self.officer,
            "accepted_at": timezone.now(),
        }
        fields.update(overrides)
        return ServiceRequest.objects.create(**fields)

    def act(self, ticket, action, **payload):
        url = reverse("ticket-lifecycle", args=[ticket.ticketNumber])
        return self.client.post(url, {"action": action, **payload}, format="json")

    # ------------------------------------------------------------- stages

    def test_a_new_request_is_pending(self):
        assert lifecycle_stage(self.make_request()) == PENDING

    def test_the_stage_follows_what_has_been_recorded(self):
        ticket = self.make_request()
        assert lifecycle_stage(ticket) == PENDING
        ticket.approved_at = timezone.now()
        assert lifecycle_stage(ticket) == APPROVED
        ticket.provided_at = timezone.now()
        assert lifecycle_stage(ticket) == PROVIDED
        ticket.status = "RESOLVED"
        assert lifecycle_stage(ticket) == COMPLETED
        ticket.declined_at = timezone.now()
        assert lifecycle_stage(ticket) == DECLINED

    def test_a_request_resolved_the_old_way_reads_as_completed(self):
        assert lifecycle_stage(self.make_request(status="CLOSED")) == COMPLETED

    # ------------------------------------------------------------ approve

    def test_approving_starts_the_work_and_tells_the_requester(self):
        ticket = self.make_request()

        response = self.act(ticket, "approve")

        assert response.status_code == 200, response.data
        ticket.refresh_from_db()
        assert ticket.status == "IN_PROGRESS"
        assert ticket.approved_by == self.officer
        assert ticket.approved_at is not None
        assert response.data["lifecycle"] == "approved"
        assert response.data["kind"] == "service"
        assert Notification.objects.filter(
            user=self.requester, ticket_number="REQ-LIFE-0001", title__contains="approved"
        ).exists()
        assert TicketAuditEntry.objects.filter(
            service_request=ticket, action=TicketAuditEntry.ACTION_REQUEST_APPROVED
        ).exists()

    def test_approving_twice_is_refused(self):
        ticket = self.make_request()
        self.act(ticket, "approve")

        response = self.act(ticket, "approve")

        assert response.status_code == 409
        assert "already been approved" in response.data["detail"]

    def test_a_request_nobody_has_accepted_cannot_be_approved(self):
        ticket = self.make_request(assigned_to=None, accepted_at=None)

        response = self.act(ticket, "approve")

        assert response.status_code == 409
        assert "accept" in response.data["detail"].lower()
        ticket.refresh_from_db()
        assert ticket.approved_at is None

    def test_a_request_waiting_for_a_purchase_cannot_be_approved(self):
        ticket = self.make_request(status="PENDING_APPROVAL")

        response = self.act(ticket, "approve")

        assert response.status_code == 409
        assert "waiting for approval" in response.data["detail"]

    # ------------------------------------------------------------ decline

    def test_declining_needs_a_reason(self):
        ticket = self.make_request()

        for payload in ({}, {"reason": "   "}):
            response = self.act(ticket, "decline", **payload)
            assert response.status_code == 400
            assert "reason" in response.data

        ticket.refresh_from_db()
        assert ticket.declined_at is None
        assert ticket.status == "OPEN"

    def test_declining_closes_the_request_and_tells_the_requester_why(self):
        ticket = self.make_request()

        response = self.act(ticket, "decline", reason="No chairs are free that day.")

        assert response.status_code == 200, response.data
        ticket.refresh_from_db()
        assert ticket.status == "CLOSED"
        assert ticket.closed_at is not None
        assert ticket.declined_by == self.officer
        assert ticket.decline_reason == "No chairs are free that day."
        assert response.data["lifecycle"] == "declined"
        assert response.data["decline_reason"] == "No chairs are free that day."
        assert response.data["closed"] is True
        assert response.data["awaiting_confirmation"] is False
        assert Notification.objects.filter(
            user=self.requester, message__contains="No chairs are free that day."
        ).exists()
        entry = TicketAuditEntry.objects.get(
            service_request=ticket, action=TicketAuditEntry.ACTION_REQUEST_DECLINED
        )
        assert entry.reason == "No chairs are free that day."

    def test_an_approved_request_can_still_be_declined(self):
        ticket = self.make_request()
        self.act(ticket, "approve")

        response = self.act(ticket, "decline", reason="The hall is booked.")

        assert response.status_code == 200
        ticket.refresh_from_db()
        assert lifecycle_stage(ticket) == DECLINED

    def test_a_provided_request_cannot_be_declined(self):
        ticket = self.make_request()
        self.act(ticket, "approve")
        self.act(ticket, "provide")

        response = self.act(ticket, "decline", reason="Too late.")

        assert response.status_code == 409

    def test_a_declined_request_cannot_be_acted_on_again(self):
        ticket = self.make_request()
        self.act(ticket, "decline", reason="Not possible.")

        for action, extra in (
            ("approve", {}),
            ("provide", {}),
            ("complete", {"summary": "Done."}),
        ):
            response = self.act(ticket, action, **extra)
            assert response.status_code == 409
            assert "declined" in response.data["detail"]

    # ------------------------------------------------------------ provide

    def test_providing_needs_an_approved_request(self):
        ticket = self.make_request()

        response = self.act(ticket, "provide")

        assert response.status_code == 409
        assert "Approve this request first" in response.data["detail"]

    def test_providing_records_who_and_when_and_keeps_the_work_going(self):
        ticket = self.make_request()
        self.act(ticket, "approve")

        response = self.act(ticket, "provide")

        assert response.status_code == 200, response.data
        ticket.refresh_from_db()
        assert ticket.status == "IN_PROGRESS"
        assert ticket.provided_by == self.officer
        assert response.data["lifecycle"] == "provided"
        assert response.data["provided_at"] is not None
        assert Notification.objects.filter(
            user=self.requester, title__contains="provided"
        ).exists()

    # ----------------------------------------------------------- complete

    def test_completing_needs_a_summary(self):
        ticket = self.make_request()
        self.act(ticket, "approve")

        response = self.act(ticket, "complete")

        assert response.status_code == 400
        assert "summary" in response.data

    def test_completing_resolves_the_request_for_the_requester_to_confirm(self):
        ticket = self.make_request()
        self.act(ticket, "approve")
        self.act(ticket, "provide")

        response = self.act(
            ticket, "complete", summary="All 24 chairs came back in good condition."
        )

        assert response.status_code == 200, response.data
        ticket.refresh_from_db()
        assert ticket.status == "RESOLVED"
        assert ticket.resolution_summary == "All 24 chairs came back in good condition."
        assert ticket.resolved_at is not None
        assert response.data["lifecycle"] == "completed"
        assert response.data["awaiting_confirmation"] is True
        assert response.data["closed"] is False

    def test_a_request_with_nothing_to_hand_over_can_be_completed_once_approved(self):
        ticket = self.make_request()
        self.act(ticket, "approve")

        response = self.act(ticket, "complete", summary="Wi-Fi set up and tested.")

        assert response.status_code == 200
        ticket.refresh_from_db()
        assert ticket.status == "RESOLVED"
        assert ticket.provided_at is None

    def test_a_pending_request_cannot_be_completed(self):
        ticket = self.make_request()

        response = self.act(ticket, "complete", summary="Done.")

        assert response.status_code == 409

    def test_a_completed_request_cannot_be_completed_again(self):
        ticket = self.make_request()
        self.act(ticket, "approve")
        self.act(ticket, "complete", summary="Done.")

        response = self.act(ticket, "complete", summary="Done again.")

        assert response.status_code == 409
        assert "already completed" in response.data["detail"]

    # ---------------------------------------------------- who and where

    def test_only_service_requests_have_these_steps(self):
        incident = Incident.objects.create(
            department=self.department,
            campus=self.campus,
            title="Broken light",
            location="Block A",
            description="Out.",
            priority="P3",
            sla="24 hours",
            status="OPEN",
            ticket_number="INC-LIFE-0001",
            assigned_to=self.officer,
            accepted_at=timezone.now(),
            **self._incident_catalogue(),
        )

        response = self.client.post(
            reverse("ticket-lifecycle", args=[incident.ticket_number]),
            {"action": "approve"},
            format="json",
        )

        assert response.status_code == 400

    def _incident_catalogue(self):
        from ismp.models import Category, Subcategory

        category = Category.objects.create(department=self.department, name="Electrical")
        subcategory = Subcategory.objects.create(
            category=category, name="Lighting", priority="P3", sla="24 hours"
        )
        return {"category": category, "subcategory": subcategory}

    def test_an_officer_of_another_department_cannot_see_the_request(self):
        ticket = self.make_request()
        self.client.force_authenticate(self.outsider)

        response = self.act(ticket, "approve")

        assert response.status_code == 404
        ticket.refresh_from_db()
        assert ticket.approved_at is None

    def test_ordinary_staff_are_refused(self):
        ticket = self.make_request()
        self.client.force_authenticate(self.plain_staff)

        assert self.act(ticket, "approve").status_code == 403

    def test_a_signed_out_visitor_is_refused(self):
        ticket = self.make_request()
        self.client.force_authenticate(None)

        assert self.act(ticket, "approve").status_code in (401, 403)

    def test_an_unknown_action_is_refused(self):
        ticket = self.make_request()

        response = self.act(ticket, "obliterate")

        assert response.status_code == 400
        assert "action" in response.data

    def test_an_unknown_request_is_not_found(self):
        url = reverse("ticket-lifecycle", args=["REQ-NOPE-9999"])

        response = self.client.post(url, {"action": "approve"}, format="json")

        assert response.status_code == 404

    def test_a_supervisor_in_the_same_department_may_act_too(self):
        supervisor = make_user(
            "supervisor", "Department Supervisor", self.campus, self.department
        )
        ticket = self.make_request()
        self.client.force_authenticate(supervisor)

        assert self.act(ticket, "approve").status_code == 200

    # ------------------------------------------------------ the queue row

    def test_the_queue_reports_the_stage_of_every_request(self):
        pending = self.make_request(ticketNumber="REQ-LIFE-0010")
        approved = self.make_request(ticketNumber="REQ-LIFE-0011")
        self.act(approved, "approve")
        declined = self.make_request(ticketNumber="REQ-LIFE-0012")
        self.act(declined, "decline", reason="Not available.")

        response = self.client.get(reverse("campus-queue"), {"kind": "service"})

        stages = {
            row["ticket_number"]: row["lifecycle"] for row in response.json()["results"]
        }
        assert stages == {
            pending.ticketNumber: "pending",
            "REQ-LIFE-0011": "approved",
            "REQ-LIFE-0012": "declined",
        }

    def test_the_history_names_each_step(self):
        ticket = self.make_request()
        self.act(ticket, "approve")
        self.act(ticket, "provide")
        self.act(ticket, "complete", summary="Back and in good order.")

        actions = list(
            TicketAuditEntry.objects.filter(service_request=ticket)
            .order_by("created_at", "pk")
            .values_list("action", flat=True)
        )

        assert TicketAuditEntry.ACTION_REQUEST_APPROVED in actions
        assert TicketAuditEntry.ACTION_REQUEST_PROVIDED in actions
        assert actions.index(TicketAuditEntry.ACTION_REQUEST_APPROVED) < actions.index(
            TicketAuditEntry.ACTION_REQUEST_PROVIDED
        )
