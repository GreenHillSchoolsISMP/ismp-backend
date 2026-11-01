import itertools
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from ismp.auto_assignment import NO_RESOLVER_REASON, auto_assign
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Notification,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE

User = get_user_model()
OFFICER = "Campus Action Officer"
_numbers = itertools.count(1)


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class AutoAssignmentTests(APITestCase):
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
        # Created in this order, so first_officer wins every tie.
        cls.first_officer = make_user(
            "first.officer", OFFICER, cls.campus, cls.department
        )
        cls.second_officer = make_user(
            "second.officer", OFFICER, cls.campus, cls.department
        )
        cls.third_officer = make_user(
            "third.officer", OFFICER, cls.campus, cls.department
        )

    # --- helpers -----------------------------------------------------------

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
            ticket_number=f"INC-TEST-{next(_numbers):04d}",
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

    def self_assign(self, user, ticket_number):
        self.client.force_authenticate(user)
        url = reverse("ticket-self-assign", args=[ticket_number])
        return self.client.post(url, format="json")

    def accept(self, user, ticket_number):
        self.client.force_authenticate(user)
        url = reverse("ticket-accept", args=[ticket_number])
        return self.client.post(url, format="json")

    def patch_status(self, user, ticket_number, **payload):
        self.client.force_authenticate(user)
        url = reverse("ticket-status-update", args=[ticket_number])
        return self.client.patch(url, payload, format="json")

    # --- workload balancing ------------------------------------------------

    def test_officer_with_the_fewest_active_tickets_is_tagged(self):
        self.make_incident(assigned_to=self.first_officer)
        self.make_incident(assigned_to=self.first_officer)
        self.make_incident(assigned_to=self.second_officer)

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.third_officer
        )

    def test_ties_go_to_the_earliest_account(self):
        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.first_officer
        )

    def test_a_run_of_tickets_is_spread_evenly(self):
        tagged = []
        for _ in range(6):
            incident = self.make_incident()
            tagged.append(auto_assign(KIND_INCIDENT, incident))

        self.assertEqual(
            tagged,
            [
                self.first_officer,
                self.second_officer,
                self.third_officer,
                self.first_officer,
                self.second_officer,
                self.third_officer,
            ],
        )

    def test_both_ticket_kinds_count_but_only_active_ones(self):
        self.make_service(assigned_to=self.first_officer)
        self.make_incident(assigned_to=self.second_officer)
        self.make_incident(assigned_to=self.third_officer, status="RESOLVED")
        self.make_incident(assigned_to=self.third_officer, status="CLOSED")

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.third_officer
        )

    def test_binned_tickets_do_not_count(self):
        self.make_incident(
            assigned_to=self.first_officer, deleted_at=timezone.now()
        )
        self.make_incident(assigned_to=self.second_officer)
        self.make_incident(assigned_to=self.third_officer)

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.first_officer
        )

    # --- campus, department and role boundaries ----------------------------

    def test_officers_from_other_campuses_or_departments_are_never_tagged(
        self,
    ):
        for officer in (
            self.first_officer,
            self.second_officer,
            self.third_officer,
        ):
            self.make_incident(assigned_to=officer)
        make_user("kampala.officer", OFFICER, self.other_campus, self.department)
        make_user("ict.officer", OFFICER, self.campus, self.other_department)

        incident = self.make_incident()

        # The outsiders have no tickets, so they would win if eligible.
        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.first_officer
        )

    def test_each_campus_gets_its_own_officers(self):
        kampala_officer = make_user(
            "kampala.officer", OFFICER, self.other_campus, self.department
        )

        kibuli = self.make_incident(campus=self.campus)
        kampala = self.make_incident(campus=self.other_campus)

        self.assertEqual(auto_assign(KIND_INCIDENT, kibuli), self.first_officer)
        self.assertEqual(auto_assign(KIND_INCIDENT, kampala), kampala_officer)
        self.assertIn("only active officer", kampala.routing_reason)

    def test_officer_who_moved_to_another_campus_is_not_eligible(self):
        profile = self.first_officer.profile
        profile.campus = self.other_campus
        profile.save()

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.second_officer
        )

    def test_inactive_officers_are_skipped(self):
        self.first_officer.is_active = False
        self.first_officer.save()

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.second_officer
        )

    def test_only_campus_action_officers_are_tagged(self):
        make_user(
            "supervisor", "Department Supervisor", self.campus, self.department
        )
        for officer in (
            self.first_officer,
            self.second_officer,
            self.third_officer,
        ):
            self.make_incident(assigned_to=officer)

        incident = self.make_incident()

        # The supervisor has no tickets but is not an officer.
        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.first_officer
        )

    # --- fallback ----------------------------------------------------------

    def test_no_officer_leaves_the_ticket_in_the_default_queue(self):
        incident = self.make_incident(campus=self.other_campus)

        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to)
        self.assertFalse(incident.auto_assigned)
        self.assertEqual(incident.routing_reason, NO_RESOLVER_REASON)
        self.assertFalse(
            TicketAuditEntry.objects.filter(incident=incident).exists()
        )
        self.assertFalse(
            Notification.objects.filter(
                ticket_number=incident.ticket_number
            ).exists()
        )

    def test_ticket_without_a_department_stays_in_the_default_queue(self):
        incident = self.make_incident(department=None)

        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to)

    def test_ticket_that_already_has_an_assignee_is_left_alone(self):
        incident = self.make_incident(assigned_to=self.second_officer)

        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.second_officer)
        self.assertFalse(incident.auto_assigned)

    def test_legacy_incident_rows_in_service_requests_are_skipped(self):
        legacy = self.make_service(ticket_type="INCIDENT")

        self.assertIsNone(auto_assign(KIND_SERVICE, legacy))

        legacy.refresh_from_db()
        self.assertIsNone(legacy.assigned_to)

    # --- recording and notices ---------------------------------------------

    def test_assignment_is_recorded_and_the_team_is_notified(self):
        kampala_officer = make_user(
            "kampala.officer", OFFICER, self.other_campus, self.department
        )
        incident = self.make_incident()

        officer = auto_assign(KIND_INCIDENT, incident)

        self.assertEqual(officer, self.first_officer)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.first_officer)
        self.assertTrue(incident.auto_assigned)
        self.assertIsNone(incident.accepted_at)
        self.assertEqual(incident.status, "OPEN")
        self.assertIn("fewest active tickets (0)", incident.routing_reason)
        self.assertIn("3 officers", incident.routing_reason)
        self.assertIn("Kibuli", incident.routing_reason)
        self.assertIn("Facilities", incident.routing_reason)

        entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_AUTO_ASSIGNED
        )
        self.assertIsNone(entry.actor)
        self.assertEqual(entry.field, "assigned_to")
        self.assertEqual(entry.new_value, "first.officer")
        self.assertEqual(entry.reason, incident.routing_reason)

        number = incident.ticket_number
        assigned_note = Notification.objects.get(
            user=self.first_officer, ticket_number=number
        )
        self.assertIn("assigned to you", assigned_note.title)

        for teammate in (self.second_officer, self.third_officer):
            note = Notification.objects.get(user=teammate, ticket_number=number)
            self.assertIn("tagged to", note.title)

        self.assertFalse(
            Notification.objects.filter(
                user=kampala_officer, ticket_number=number
            ).exists()
        )
        self.assertFalse(
            Notification.objects.filter(
                user=self.requester, ticket_number=number
            ).exists()
        )

    def test_service_request_is_tagged_and_recorded(self):
        self.make_service(assigned_to=self.first_officer)
        ticket = self.make_service()

        officer = auto_assign(KIND_SERVICE, ticket)

        self.assertEqual(officer, self.second_officer)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.second_officer)
        self.assertTrue(ticket.auto_assigned)
        self.assertTrue(
            TicketAuditEntry.objects.filter(
                service_request=ticket,
                action=TicketAuditEntry.ACTION_AUTO_ASSIGNED,
            ).exists()
        )

    # --- takeover ----------------------------------------------------------

    def test_another_officer_can_take_over_a_tagged_ticket(self):
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)  # tags first_officer

        response = self.self_assign(
            self.second_officer, incident.ticket_number
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.second_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertIsNotNone(incident.accepted_at)
        self.assertEqual(incident.status, "IN_PROGRESS")

        entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_SELF_ASSIGNED
        )
        self.assertEqual(entry.old_value, "first.officer")
        self.assertEqual(entry.new_value, "second.officer")

        note = Notification.objects.get(
            user=self.first_officer,
            ticket_number=incident.ticket_number,
            title__contains="picked up",
        )
        self.assertIn("picked it up", note.message)

        # The takeover is final: a third officer cannot take it as well.
        second = self.self_assign(self.third_officer, incident.ticket_number)
        self.assertEqual(second.status_code, 409)

    def test_tagged_officer_can_self_assign_their_own_ticket(self):
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        response = self.self_assign(self.first_officer, incident.ticket_number)

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.first_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertFalse(
            Notification.objects.filter(
                user=self.first_officer,
                ticket_number=incident.ticket_number,
                title__contains="picked up",
            ).exists()
        )

    def test_service_request_takeover(self):
        ticket = self.make_service()
        auto_assign(KIND_SERVICE, ticket)

        response = self.self_assign(self.second_officer, ticket.ticketNumber)

        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.second_officer)
        self.assertFalse(ticket.auto_assigned)

    def test_accepted_ticket_is_locked_against_takeover(self):
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        accepted = self.accept(self.first_officer, incident.ticket_number)
        self.assertEqual(accepted.status_code, 200)
        incident.refresh_from_db()
        self.assertFalse(incident.auto_assigned)
        self.assertIsNotNone(incident.accepted_at)

        taken = self.self_assign(self.second_officer, incident.ticket_number)
        self.assertEqual(taken.status_code, 409)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.first_officer)

    def test_self_assigned_ticket_is_not_open_for_takeover(self):
        incident = self.make_incident()
        self.self_assign(self.first_officer, incident.ticket_number)

        taken = self.self_assign(self.second_officer, incident.ticket_number)

        self.assertEqual(taken.status_code, 409)

    # --- safety ------------------------------------------------------------

    def test_engine_failure_never_raises(self):
        incident = self.make_incident()

        with mock.patch(
            "ismp.auto_assignment._auto_assign",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertLogs("ismp.auto_assignment", level="ERROR"):
                result = auto_assign(KIND_INCIDENT, incident)

        self.assertIsNone(result)
        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to)

    # --- reassign ----------------------------------------------------------

    def test_supervisor_reassign_clears_the_tagged_state(self):
        supervisor = make_user(
            "supervisor", "Department Supervisor", self.campus, self.department
        )
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        self.client.force_authenticate(supervisor)
        url = reverse("ticket-reassign", args=[incident.ticket_number])
        response = self.client.post(
            url,
            {
                "technician_id": self.second_officer.pk,
                "reason": "The tagged officer is on leave.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.second_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertIsNone(incident.accepted_at)

        # A supervisor's decision is final: nobody can take it over.
        taken = self.self_assign(self.third_officer, incident.ticket_number)
        self.assertEqual(taken.status_code, 409)

    # --- status updates and tracking ---------------------------------------

    def test_tracking_hides_a_tag_until_it_is_accepted(self):
        from ismp.views import _assignment_fields

        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)
        incident.refresh_from_db()

        before = _assignment_fields(incident, self.requester)
        self.assertFalse(before["is_assigned"])
        self.assertIsNone(before["assigned_to_name"])

        self.accept(self.first_officer, incident.ticket_number)
        incident.refresh_from_db()
        after = _assignment_fields(incident, self.requester)
        self.assertTrue(after["is_assigned"])
        self.assertEqual(after["assigned_to_name"], "first.officer")

    def test_tracking_shows_the_officer_who_took_over(self):
        from ismp.views import _assignment_fields

        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        self.self_assign(self.second_officer, incident.ticket_number)
        incident.refresh_from_db()

        fields = _assignment_fields(incident, self.requester)
        self.assertTrue(fields["is_assigned"])
        self.assertEqual(fields["assigned_to_name"], "second.officer")

    def test_updating_status_of_a_tagged_ticket_takes_it_over(self):
        from ismp.views import _assignment_fields

        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        response = self.patch_status(
            self.second_officer, incident.ticket_number, status="IN_PROGRESS"
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.second_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertIsNotNone(incident.accepted_at)
        self.assertEqual(incident.status, "IN_PROGRESS")

        entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_SELF_ASSIGNED
        )
        self.assertEqual(entry.old_value, "first.officer")
        self.assertEqual(entry.new_value, "second.officer")
        self.assertTrue(
            Notification.objects.filter(
                user=self.first_officer,
                ticket_number=incident.ticket_number,
                title__contains="picked up",
            ).exists()
        )

        # The requester sees the person who is really working on it.
        seen = _assignment_fields(incident, self.requester)
        self.assertTrue(seen["is_assigned"])
        self.assertEqual(seen["assigned_to_name"], "second.officer")

    def test_tagged_officer_updating_status_accepts_the_ticket(self):
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        response = self.patch_status(
            self.first_officer, incident.ticket_number, status="IN_PROGRESS"
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.first_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertIsNotNone(incident.accepted_at)
        self.assertFalse(
            Notification.objects.filter(
                user=self.first_officer,
                ticket_number=incident.ticket_number,
                title__contains="picked up",
            ).exists()
        )

    def test_status_update_takes_over_a_tagged_service_request(self):
        ticket = self.make_service()
        auto_assign(KIND_SERVICE, ticket)

        response = self.patch_status(
            self.second_officer, ticket.ticketNumber, status="IN_PROGRESS"
        )

        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.second_officer)
        self.assertFalse(ticket.auto_assigned)

    def test_status_update_leaves_a_claimed_ticket_with_its_assignee(self):
        incident = self.make_incident()
        self.self_assign(self.first_officer, incident.ticket_number)

        response = self.patch_status(
            self.second_officer,
            incident.ticket_number,
            status="RESOLVED",
            resolution_summary="Replaced the bulb.",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.first_officer)
        self.assertFalse(
            TicketAuditEntry.objects.filter(
                incident=incident,
                actor=self.second_officer,
                action=TicketAuditEntry.ACTION_SELF_ASSIGNED,
            ).exists()
        )

    def test_taking_over_a_tagged_ticket_tells_the_rest_of_the_team(self):
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)  # tags first_officer

        self.self_assign(self.second_officer, incident.ticket_number)

        number = incident.ticket_number
        note = Notification.objects.get(
            user=self.third_officer,
            ticket_number=number,
            title__contains="picked up",
        )
        self.assertIn("second.officer", note.title)
        # The officer it was tagged to gets exactly one notice.
        self.assertEqual(
            Notification.objects.filter(
                user=self.first_officer,
                ticket_number=number,
                title__contains="picked up",
            ).count(),
            1,
        )
        self.assertFalse(
            Notification.objects.filter(
                user=self.second_officer,
                ticket_number=number,
                title__contains="picked up",
            ).exists()
        )

    def test_accepting_a_tagged_ticket_tells_the_rest_of_the_team(self):
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)  # tags first_officer

        self.accept(self.first_officer, incident.ticket_number)

        number = incident.ticket_number
        for teammate in (self.second_officer, self.third_officer):
            note = Notification.objects.get(
                user=teammate,
                ticket_number=number,
                title__contains="picked up",
            )
            self.assertIn("first.officer", note.title)
        self.assertFalse(
            Notification.objects.filter(
                user=self.first_officer,
                ticket_number=number,
                title__contains="picked up",
            ).exists()
        )