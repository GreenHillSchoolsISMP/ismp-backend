import itertools
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from ismp.auto_assignment import NO_RESOLVER_REASON, auto_assign
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Notification,
    ResolverResponsibility,
    Service,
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
        cls.lighting = Subcategory.objects.create(
            category=cls.category,
            name="Lighting",
            priority="P3",
            sla="24 hours",
        )
        cls.sockets = Subcategory.objects.create(
            category=cls.category,
            name="Sockets",
            priority="P3",
            sla="24 hours",
        )
        cls.service = Service.objects.create(
            name="Socket fitting",
            description="Fit a socket.",
            department=cls.department,
            approval_person="Head of Facilities",
            fulfilment_target="3 days",
        )
        cls.requester = make_user("requester", "Staff")
        cls.dept_officer = make_user(
            "dept.officer", OFFICER, cls.campus, cls.department
        )
        cls.cat_officer = make_user(
            "cat.officer", OFFICER, cls.campus, cls.department
        )
        cls.sub_officer = make_user(
            "sub.officer", OFFICER, cls.campus, cls.department
        )

    # --- helpers -----------------------------------------------------------

    def make_incident(self, **overrides):
        fields = dict(
            requester=self.requester,
            department=self.department,
            category=self.category,
            subcategory=self.lighting,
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

    def responsibility(self, resolver, **overrides):
        fields = dict(
            resolver=resolver,
            department=self.department,
            campus=self.campus,
        )
        fields.update(overrides)
        return ResolverResponsibility.objects.create(**fields)

    def self_assign(self, user, ticket_number):
        self.client.force_authenticate(user)
        url = reverse("ticket-self-assign", args=[ticket_number])
        return self.client.post(url, format="json")

    def accept(self, user, ticket_number):
        self.client.force_authenticate(user)
        url = reverse("ticket-accept", args=[ticket_number])
        return self.client.post(url, format="json")

    # --- matching ----------------------------------------------------------

    def test_most_specific_responsibility_wins_for_incidents(self):
        self.responsibility(self.dept_officer)
        category_rule = self.responsibility(
            self.cat_officer, category=self.category
        )
        subcategory_rule = self.responsibility(
            self.sub_officer,
            category=self.category,
            subcategory=self.lighting,
        )

        incident = self.make_incident()
        self.assertEqual(auto_assign(KIND_INCIDENT, incident), self.sub_officer)

        # A different subcategory falls back to the category responsibility.
        incident = self.make_incident(subcategory=self.sockets)
        self.assertEqual(auto_assign(KIND_INCIDENT, incident), self.cat_officer)

        subcategory_rule.is_active = False
        subcategory_rule.save()
        incident = self.make_incident()
        self.assertEqual(auto_assign(KIND_INCIDENT, incident), self.cat_officer)

        category_rule.is_active = False
        category_rule.save()
        incident = self.make_incident()
        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.dept_officer
        )

    def test_service_responsibility_wins_for_service_requests(self):
        self.responsibility(self.dept_officer)
        self.responsibility(self.sub_officer, service=self.service)

        with_service = self.make_service(service=self.service)
        self.assertEqual(
            auto_assign(KIND_SERVICE, with_service), self.sub_officer
        )

        without_service = self.make_service()
        self.assertEqual(
            auto_assign(KIND_SERVICE, without_service), self.dept_officer
        )

    def test_lowest_priority_number_is_chosen(self):
        self.responsibility(self.cat_officer, priority=2)
        self.responsibility(self.dept_officer, priority=1)

        incident = self.make_incident()
        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.dept_officer
        )

    # --- campus and department boundaries ----------------------------------

    def test_resolvers_from_other_campuses_or_departments_are_never_tagged(
        self,
    ):
        kampala_officer = make_user(
            "kampala.officer", OFFICER, self.other_campus, self.department
        )
        ict_officer = make_user(
            "ict.officer", OFFICER, self.campus, self.other_department
        )
        self.responsibility(kampala_officer, campus=self.other_campus)
        self.responsibility(ict_officer, department=self.other_department)

        incident = self.make_incident()
        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))
        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to)

    def test_each_campus_gets_its_own_resolver(self):
        kampala_officer = make_user(
            "kampala.officer", OFFICER, self.other_campus, self.department
        )
        self.responsibility(self.dept_officer)
        self.responsibility(kampala_officer, campus=self.other_campus)

        kibuli = self.make_incident(campus=self.campus)
        kampala = self.make_incident(campus=self.other_campus)
        self.assertEqual(auto_assign(KIND_INCIDENT, kibuli), self.dept_officer)
        self.assertEqual(auto_assign(KIND_INCIDENT, kampala), kampala_officer)

    def test_officer_who_moved_campus_is_skipped(self):
        self.responsibility(self.dept_officer)
        profile = self.dept_officer.profile
        profile.campus = self.other_campus
        profile.save()

        incident = self.make_incident()
        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

    def test_inactive_responsibility_and_inactive_officer_are_skipped(self):
        rule = self.responsibility(self.dept_officer, is_active=False)
        incident = self.make_incident()
        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

        rule.is_active = True
        rule.save()
        self.dept_officer.is_active = False
        self.dept_officer.save()
        incident = self.make_incident()
        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

    # --- fallback ----------------------------------------------------------

    def test_no_responsible_resolver_leaves_ticket_in_the_default_queue(self):
        incident = self.make_incident()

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

    def test_ticket_that_already_has_an_assignee_is_left_alone(self):
        self.responsibility(self.dept_officer)
        incident = self.make_incident(assigned_to=self.cat_officer)

        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.cat_officer)
        self.assertFalse(incident.auto_assigned)

    def test_legacy_incident_rows_in_service_requests_are_skipped(self):
        self.responsibility(self.dept_officer)
        legacy = self.make_service(ticket_type="INCIDENT")

        self.assertIsNone(auto_assign(KIND_SERVICE, legacy))

        legacy.refresh_from_db()
        self.assertIsNone(legacy.assigned_to)

    # --- recording and notices ---------------------------------------------

    def test_assignment_is_recorded_and_the_team_is_notified(self):
        self.responsibility(self.dept_officer)
        kampala_officer = make_user(
            "kampala.officer", OFFICER, self.other_campus, self.department
        )
        incident = self.make_incident()

        resolver = auto_assign(KIND_INCIDENT, incident)

        self.assertEqual(resolver, self.dept_officer)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.dept_officer)
        self.assertTrue(incident.auto_assigned)
        self.assertIsNone(incident.accepted_at)
        self.assertEqual(incident.status, "OPEN")
        self.assertIn("Kibuli", incident.routing_reason)
        self.assertIn("Facilities", incident.routing_reason)

        entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_AUTO_ASSIGNED
        )
        self.assertIsNone(entry.actor)
        self.assertEqual(entry.field, "assigned_to")
        self.assertEqual(entry.new_value, "dept.officer")
        self.assertEqual(entry.reason, incident.routing_reason)

        number = incident.ticket_number
        assigned_note = Notification.objects.get(
            user=self.dept_officer, ticket_number=number
        )
        self.assertIn("assigned to you", assigned_note.title)

        for teammate in (self.cat_officer, self.sub_officer):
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
        self.responsibility(self.sub_officer, service=self.service)
        ticket = self.make_service(service=self.service)

        resolver = auto_assign(KIND_SERVICE, ticket)

        self.assertEqual(resolver, self.sub_officer)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.sub_officer)
        self.assertTrue(ticket.auto_assigned)
        self.assertTrue(
            TicketAuditEntry.objects.filter(
                service_request=ticket,
                action=TicketAuditEntry.ACTION_AUTO_ASSIGNED,
            ).exists()
        )

    # --- takeover ----------------------------------------------------------

    def test_another_officer_can_take_over_a_tagged_ticket(self):
        self.responsibility(self.sub_officer)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        response = self.self_assign(self.cat_officer, incident.ticket_number)

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.cat_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertIsNotNone(incident.accepted_at)
        self.assertEqual(incident.status, "IN_PROGRESS")

        entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_SELF_ASSIGNED
        )
        self.assertEqual(entry.old_value, "sub.officer")
        self.assertEqual(entry.new_value, "cat.officer")

        note = Notification.objects.get(
            user=self.sub_officer,
            ticket_number=incident.ticket_number,
            title__contains="picked up",
        )
        self.assertIn("picked it up", note.message)

        # The takeover is final: a third officer cannot take it as well.
        second = self.self_assign(self.dept_officer, incident.ticket_number)
        self.assertEqual(second.status_code, 409)

    def test_tagged_resolver_can_self_assign_their_own_ticket(self):
        self.responsibility(self.sub_officer)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        response = self.self_assign(self.sub_officer, incident.ticket_number)

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.sub_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertFalse(
            Notification.objects.filter(
                user=self.sub_officer,
                ticket_number=incident.ticket_number,
                title__contains="picked up",
            ).exists()
        )

    def test_service_request_takeover(self):
        self.responsibility(self.sub_officer)
        ticket = self.make_service()
        auto_assign(KIND_SERVICE, ticket)

        response = self.self_assign(self.cat_officer, ticket.ticketNumber)

        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.cat_officer)
        self.assertFalse(ticket.auto_assigned)

    def test_accepted_ticket_is_locked_against_takeover(self):
        self.responsibility(self.sub_officer)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        accepted = self.accept(self.sub_officer, incident.ticket_number)
        self.assertEqual(accepted.status_code, 200)
        incident.refresh_from_db()
        self.assertFalse(incident.auto_assigned)
        self.assertIsNotNone(incident.accepted_at)

        taken = self.self_assign(self.cat_officer, incident.ticket_number)
        self.assertEqual(taken.status_code, 409)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.sub_officer)

    def test_self_assigned_ticket_is_not_open_for_takeover(self):
        incident = self.make_incident()
        self.self_assign(self.sub_officer, incident.ticket_number)

        taken = self.self_assign(self.cat_officer, incident.ticket_number)

        self.assertEqual(taken.status_code, 409)

    # --- safety ------------------------------------------------------------

    def test_engine_failure_never_raises(self):
        self.responsibility(self.dept_officer)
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

        # --- reassign and responsibility validation -----------------------------

    def test_supervisor_reassign_clears_the_tagged_state(self):
        supervisor = make_user(
            "supervisor", "Department Supervisor", self.campus, self.department
        )
        self.responsibility(self.sub_officer)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        self.client.force_authenticate(supervisor)
        url = reverse("ticket-reassign", args=[incident.ticket_number])
        response = self.client.post(
            url,
            {
                "technician_id": self.cat_officer.pk,
                "reason": "The tagged resolver is on leave.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.cat_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertIsNone(incident.accepted_at)

        # A supervisor's decision is final: nobody can take it over.
        taken = self.self_assign(self.dept_officer, incident.ticket_number)
        self.assertEqual(taken.status_code, 409)

    def test_responsibility_must_match_officers_campus_and_department(self):
        from django.core.exceptions import ValidationError

        wrong_campus = ResolverResponsibility(
            resolver=self.dept_officer,
            department=self.department,
            campus=self.other_campus,
        )
        with self.assertRaises(ValidationError) as ctx:
            wrong_campus.full_clean()
        self.assertIn("resolver", ctx.exception.message_dict)

        wrong_department = ResolverResponsibility(
            resolver=self.dept_officer,
            department=self.other_department,
            campus=self.campus,
        )
        with self.assertRaises(ValidationError) as ctx:
            wrong_department.full_clean()
        self.assertIn("resolver", ctx.exception.message_dict)

    def test_only_campus_action_officers_can_be_resolvers(self):
        from django.core.exceptions import ValidationError

        supervisor = make_user(
            "supervisor", "Department Supervisor", self.campus, self.department
        )
        rule = ResolverResponsibility(
            resolver=supervisor,
            department=self.department,
            campus=self.campus,
        )
        with self.assertRaises(ValidationError) as ctx:
            rule.full_clean()
        self.assertIn("resolver", ctx.exception.message_dict)

    def test_category_subcategory_and_service_must_belong_to_the_department(
        self,
    ):
        from django.core.exceptions import ValidationError

        ict_category = Category.objects.create(
            department=self.other_department, name="Hardware"
        )
        rule = ResolverResponsibility(
            resolver=self.dept_officer,
            department=self.department,
            campus=self.campus,
            category=ict_category,
        )
        with self.assertRaises(ValidationError) as ctx:
            rule.full_clean()
        self.assertIn("category", ctx.exception.message_dict)

        mismatched = ResolverResponsibility(
            resolver=self.dept_officer,
            department=self.department,
            campus=self.campus,
            category=self.category,
            subcategory=Subcategory.objects.create(
                category=ict_category,
                name="Laptops",
                priority="P3",
                sla="24 hours",
            ),
        )
        with self.assertRaises(ValidationError) as ctx:
            mismatched.full_clean()
        self.assertIn("subcategory", ctx.exception.message_dict)

    def test_tracking_hides_a_tag_until_it_is_accepted(self):
        from ismp.views import _assignment_fields

        self.responsibility(self.sub_officer)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)
        incident.refresh_from_db()

        before = _assignment_fields(incident, self.requester)
        self.assertFalse(before["is_assigned"])
        self.assertIsNone(before["assigned_to_name"])

        self.accept(self.sub_officer, incident.ticket_number)
        incident.refresh_from_db()
        after = _assignment_fields(incident, self.requester)
        self.assertTrue(after["is_assigned"])
        self.assertEqual(after["assigned_to_name"], "sub.officer")

    def test_tracking_shows_the_officer_who_took_over(self):
        from ismp.views import _assignment_fields

        self.responsibility(self.sub_officer)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        self.self_assign(self.cat_officer, incident.ticket_number)
        incident.refresh_from_db()

        fields = _assignment_fields(incident, self.requester)
        self.assertTrue(fields["is_assigned"])
        self.assertEqual(fields["assigned_to_name"], "cat.officer")

    def patch_status(self, user, ticket_number, **payload):
        self.client.force_authenticate(user)
        url = reverse("ticket-status-update", args=[ticket_number])
        return self.client.patch(url, payload, format="json")

    def test_updating_status_of_a_tagged_ticket_takes_it_over(self):
        from ismp.views import _assignment_fields

        self.responsibility(self.sub_officer)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        response = self.patch_status(
            self.cat_officer, incident.ticket_number, status="IN_PROGRESS"
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.cat_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertIsNotNone(incident.accepted_at)
        self.assertEqual(incident.status, "IN_PROGRESS")

        entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_SELF_ASSIGNED
        )
        self.assertEqual(entry.old_value, "sub.officer")
        self.assertEqual(entry.new_value, "cat.officer")
        self.assertTrue(
            Notification.objects.filter(
                user=self.sub_officer,
                ticket_number=incident.ticket_number,
                title__contains="picked up",
            ).exists()
        )

        # The requester sees the person who is really working on it.
        seen = _assignment_fields(incident, self.requester)
        self.assertTrue(seen["is_assigned"])
        self.assertEqual(seen["assigned_to_name"], "cat.officer")

    def test_tagged_resolver_updating_status_accepts_the_ticket(self):
        self.responsibility(self.sub_officer)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        response = self.patch_status(
            self.sub_officer, incident.ticket_number, status="IN_PROGRESS"
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.sub_officer)
        self.assertFalse(incident.auto_assigned)
        self.assertIsNotNone(incident.accepted_at)
        self.assertFalse(
            Notification.objects.filter(
                user=self.sub_officer,
                ticket_number=incident.ticket_number,
                title__contains="picked up",
            ).exists()
        )

    def test_status_update_takes_over_a_tagged_service_request(self):
        self.responsibility(self.sub_officer)
        ticket = self.make_service()
        auto_assign(KIND_SERVICE, ticket)

        response = self.patch_status(
            self.cat_officer, ticket.ticketNumber, status="IN_PROGRESS"
        )

        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.cat_officer)
        self.assertFalse(ticket.auto_assigned)

    def test_status_update_leaves_a_claimed_ticket_with_its_assignee(self):
        incident = self.make_incident()
        self.self_assign(self.sub_officer, incident.ticket_number)

        response = self.patch_status(
            self.cat_officer,
            incident.ticket_number,
            status="RESOLVED",
            resolution_summary="Replaced the bulb.",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.sub_officer)
        self.assertFalse(
            TicketAuditEntry.objects.filter(
                incident=incident,
                actor=self.cat_officer,
                action=TicketAuditEntry.ACTION_SELF_ASSIGNED,
            ).exists()
        )