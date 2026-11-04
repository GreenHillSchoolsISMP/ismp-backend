import itertools
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from ismp.auto_assignment import auto_assign
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Notification,
    ResolverAvailability,
    SLATarget,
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


class AvailabilityBase(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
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
        cls.first_officer = make_user(
            "first.officer", OFFICER, cls.campus, cls.department
        )
        cls.second_officer = make_user(
            "second.officer", OFFICER, cls.campus, cls.department
        )
        cls.third_officer = make_user(
            "third.officer", OFFICER, cls.campus, cls.department
        )
        cls.officers = [
            cls.first_officer,
            cls.second_officer,
            cls.third_officer,
        ]
        cls.supervisor = make_user(
            "supervisor", "Department Supervisor", cls.campus, cls.department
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
            ticket_number=f"INC-AVAIL-{next(_numbers):04d}",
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

    def set_availability(self, user, **fields):
        return ResolverAvailability.objects.update_or_create(
            user=user, defaults=fields
        )[0]

    def self_assign(self, user, ticket_number):
        self.client.force_authenticate(user)
        url = reverse("ticket-self-assign", args=[ticket_number])
        return self.client.post(url, format="json")

    def get_availability(self, user):
        self.client.force_authenticate(user)
        return self.client.get(reverse("resolver-availability"))

    def patch_availability(self, user, payload):
        self.client.force_authenticate(user)
        return self.client.patch(
            reverse("resolver-availability"), payload, format="json"
        )

    def suggested_ids(self, ticket):
        return set(ticket.suggested_resolvers.values_list("resolver", flat=True))


class AvailabilityReturnEscalationTests(AvailabilityBase):
    def run_escalation_check(self, now):
        output = StringIO()
        errors = StringIO()
        with patch(
            "ismp.management.commands.check_sla_escalations.timezone.now",
            return_value=now,
        ):
            call_command(
                "check_sla_escalations",
                stdout=output,
                stderr=errors,
            )
        self.assertEqual(errors.getvalue(), "")
        return output.getvalue()

    def test_return_before_unpicked_escalation_starts_a_fresh_timer(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=120,
            unpicked_wait_minutes=5,
        )
        due_at = now + timedelta(hours=1)
        incident = self.make_incident(
            assigned_to=self.first_officer,
            accepted_at=None,
            unpicked_since=now - timedelta(minutes=10),
            sla_due_at=due_at,
        )
        previous_unpicked_episode = incident.unpicked_episode
        previous_sla_episode = incident.sla_escalation_episode

        response = self.patch_availability(
            self.first_officer,
            {"is_available": False},
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to_id)
        self.assertIsNone(incident.accepted_at)
        self.assertGreaterEqual(incident.unpicked_since, now)
        self.assertEqual(
            incident.unpicked_episode, previous_unpicked_episode + 1
        )
        self.assertEqual(
            incident.sla_escalation_episode, previous_sla_episode + 1
        )
        self.assertEqual(incident.sla_due_at, due_at)

        self.run_escalation_check(now + timedelta(minutes=1))
        self.assertFalse(
            incident.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_UNPICKED
            ).exists()
        )

    def test_return_after_pending_unpicked_event_suppresses_old_notification(self):
        now = timezone.now()
        incident = self.make_incident(
            assigned_to=self.first_officer,
            accepted_at=None,
            unpicked_since=now - timedelta(minutes=10),
            sla_due_at=now + timedelta(hours=1),
        )
        event = IncidentSlaEscalation.objects.create(
            incident=incident,
            episode=incident.sla_escalation_episode,
            event_type=IncidentSlaEscalation.EVENT_UNPICKED,
            unpicked_episode=incident.unpicked_episode,
        )
        due_at = incident.sla_due_at

        response = self.patch_availability(
            self.first_officer,
            {"is_available": False},
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        event.refresh_from_db()
        self.assertIsNone(incident.assigned_to_id)
        self.assertGreaterEqual(incident.unpicked_since, now)
        self.assertEqual(incident.unpicked_episode, 2)
        self.assertEqual(incident.sla_escalation_episode, 2)
        self.assertEqual(incident.sla_due_at, due_at)
        self.assertTrue(IncidentSlaEscalation.objects.filter(pk=event.pk).exists())
        self.assertFalse(Notification.objects.filter(sla_escalation=event).exists())

        self.run_escalation_check(now + timedelta(minutes=1))
        self.assertFalse(Notification.objects.filter(sla_escalation=event).exists())


class EngineAvailabilityTests(AvailabilityBase):
    def test_an_unavailable_officer_is_skipped(self):
        self.set_availability(self.first_officer, is_available=False)

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.second_officer
        )
        self.assertIn("1 other officer skipped", incident.routing_reason)

    def test_an_officer_with_no_availability_row_can_be_tagged(self):
        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.first_officer
        )
        self.assertFalse(ResolverAvailability.objects.exists())

    def test_an_officer_at_their_cap_is_skipped(self):
        for officer in self.officers:
            self.make_incident(assigned_to=officer)
        self.set_availability(self.first_officer, ticket_cap=1)

        incident = self.make_incident()

        # Without the cap, first_officer would win the tie.
        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.second_officer
        )

    def test_an_officer_below_their_cap_can_be_tagged(self):
        for officer in self.officers:
            self.make_incident(assigned_to=officer)
        self.set_availability(self.first_officer, ticket_cap=2)

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.first_officer
        )

    def test_the_cap_counts_only_active_tickets(self):
        self.make_incident(assigned_to=self.first_officer, status="RESOLVED")
        self.make_incident(assigned_to=self.first_officer, status="CLOSED")
        self.set_availability(self.first_officer, ticket_cap=1)

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.first_officer
        )

    def test_the_cap_counts_service_requests_too(self):
        for officer in self.officers:
            self.make_service(assigned_to=officer)
        self.set_availability(self.first_officer, ticket_cap=1)

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.second_officer
        )

    def test_unavailable_and_at_cap_officers_can_still_pick_by_hand(self):
        self.set_availability(
            self.first_officer, is_available=False, ticket_cap=1
        )
        self.make_incident(assigned_to=self.first_officer)
        incident = self.make_incident()

        response = self.self_assign(self.first_officer, incident.ticket_number)

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.first_officer)

    def test_the_skipped_note_is_a_separate_sentence(self):
        self.set_availability(self.first_officer, is_available=False)
        incident = self.make_incident()

        auto_assign(KIND_INCIDENT, incident)

        self.assertIn(
            ". 1 other officer skipped (unavailable or at their ticket cap).",
            incident.routing_reason,
        )

class NobodyCanTakeTests(AvailabilityBase):
    def test_a_ticket_nobody_can_take_stays_open_and_unassigned(self):
        for officer in self.officers:
            self.set_availability(officer, is_available=False)
        incident = self.make_incident()

        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to)
        self.assertFalse(incident.auto_assigned)
        self.assertEqual(incident.status, "OPEN")
        self.assertIn("suggested for 3 officers", incident.routing_reason)
        self.assertEqual(
            self.suggested_ids(incident), {o.pk for o in self.officers}
        )
        self.assertFalse(
            TicketAuditEntry.objects.filter(incident=incident).exists()
        )

    def test_every_suggested_officer_is_notified(self):
        for officer in self.officers:
            self.set_availability(officer, is_available=False)
        outsider = make_user(
            "kampala.officer", OFFICER, self.other_campus, self.department
        )
        incident = self.make_incident()

        auto_assign(KIND_INCIDENT, incident)

        for officer in self.officers:
            note = Notification.objects.get(
                user=officer, ticket_number=incident.ticket_number
            )
            self.assertIn("waiting for someone", note.title)
        for other in (outsider, self.requester, self.supervisor):
            self.assertFalse(
                Notification.objects.filter(
                    user=other, ticket_number=incident.ticket_number
                ).exists()
            )
        self.assertNotIn(outsider.pk, self.suggested_ids(incident))

    def test_officers_at_their_cap_make_a_ticket_unassigned_too(self):
        for officer in self.officers:
            self.make_incident(assigned_to=officer)
            self.set_availability(officer, ticket_cap=1)
        incident = self.make_incident()

        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to)
        self.assertEqual(
            self.suggested_ids(incident), {o.pk for o in self.officers}
        )

    def test_a_service_request_nobody_can_take_is_suggested_too(self):
        for officer in self.officers:
            self.set_availability(officer, is_available=False)
        ticket = self.make_service()

        self.assertIsNone(auto_assign(KIND_SERVICE, ticket))

        ticket.refresh_from_db()
        self.assertIsNone(ticket.assigned_to)
        self.assertEqual(
            self.suggested_ids(ticket), {o.pk for o in self.officers}
        )

    def test_a_ticket_with_no_officers_at_all_has_no_suggestions(self):
        incident = self.make_incident(campus=self.other_campus)

        self.assertIsNone(auto_assign(KIND_INCIDENT, incident))

        self.assertEqual(self.suggested_ids(incident), set())

    def test_picking_a_suggested_ticket_clears_the_suggestions(self):
        for officer in self.officers:
            self.set_availability(officer, is_available=False)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)
        self.assertEqual(len(self.suggested_ids(incident)), 3)

        response = self.self_assign(
            self.second_officer, incident.ticket_number
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.assigned_to, self.second_officer)
        self.assertEqual(self.suggested_ids(incident), set())

    def test_a_supervisor_reassigning_a_suggested_ticket_clears_it(self):
        for officer in self.officers:
            self.set_availability(officer, is_available=False)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        self.client.force_authenticate(self.supervisor)
        response = self.client.post(
            reverse("ticket-reassign", args=[incident.ticket_number]),
            {
                "technician_id": self.third_officer.pk,
                "reason": "Covering the queue.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.suggested_ids(incident), set())

    def test_a_second_officer_cannot_pick_an_already_picked_ticket(self):
        for officer in self.officers:
            self.set_availability(officer, is_available=False)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)
        self.self_assign(self.first_officer, incident.ticket_number)

        response = self.self_assign(
            self.second_officer, incident.ticket_number
        )

        self.assertEqual(response.status_code, 409)

    def test_picking_a_suggested_ticket_tells_the_rest_of_the_team(self):
        for officer in self.officers:
            self.set_availability(officer, is_available=False)
        outsider = make_user(
            "kampala.officer", OFFICER, self.other_campus, self.department
        )
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        self.self_assign(self.second_officer, incident.ticket_number)

        number = incident.ticket_number
        for teammate in (self.first_officer, self.third_officer):
            note = Notification.objects.get(
                user=teammate, ticket_number=number, title__contains="picked up"
            )
            self.assertIn("second.officer", note.title)
        for other in (self.second_officer, outsider, self.requester):
            self.assertFalse(
                Notification.objects.filter(
                    user=other,
                    ticket_number=number,
                    title__contains="picked up",
                ).exists()
            )

    def test_reassigning_a_waiting_ticket_tells_the_suggested_officers(self):
        for officer in self.officers:
            self.set_availability(officer, is_available=False)
        outsider = make_user(
            "kampala.officer", OFFICER, self.other_campus, self.department
        )
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        self.client.force_authenticate(self.supervisor)
        response = self.client.post(
            reverse("ticket-reassign", args=[incident.ticket_number]),
            {
                "technician_id": self.third_officer.pk,
                "reason": "Covering the queue.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        number = incident.ticket_number
        for teammate in (self.first_officer, self.second_officer):
            note = Notification.objects.get(
                user=teammate,
                ticket_number=number,
                title__contains="was assigned to",
            )
            self.assertIn("third.officer", note.title)
        # The new assignee gets the normal notice, and nobody else is told.
        assigned = Notification.objects.get(
            user=self.third_officer,
            ticket_number=number,
            title__contains="was assigned to",
        )
        self.assertIn("assigned to you", assigned.title)
        for other in (outsider, self.requester, self.supervisor):
            self.assertFalse(
                Notification.objects.filter(
                    user=other,
                    ticket_number=number,
                    title__contains="was assigned to",
                ).exists()
            )
        self.assertEqual(self.suggested_ids(incident), set())

    def test_status_cannot_be_updated_on_a_waiting_ticket(self):
        for officer in self.officers:
            self.set_availability(officer, is_available=False)
        incident = self.make_incident()
        auto_assign(KIND_INCIDENT, incident)

        self.client.force_authenticate(self.first_officer)
        response = self.client.patch(
            reverse("ticket-status-update", args=[incident.ticket_number]),
            {"status": "IN_PROGRESS"},
            format="json",
        )

        self.assertEqual(response.status_code, 409)
        incident.refresh_from_db()
        self.assertIsNone(incident.assigned_to)
        self.assertEqual(len(self.suggested_ids(incident)), 3)


class AvailabilityEndpointTests(AvailabilityBase):
    def test_defaults_are_available_with_no_cap(self):
        response = self.get_availability(self.first_officer)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data,
            {
                "is_available": True,
                "ticket_cap": None,
                "active_ticket_count": 0,
            },
        )

    def test_the_cap_and_active_count_are_shown(self):
        self.set_availability(self.first_officer, ticket_cap=5)
        self.make_incident(assigned_to=self.first_officer)
        self.make_service(assigned_to=self.first_officer)
        self.make_incident(assigned_to=self.first_officer, status="RESOLVED")

        response = self.get_availability(self.first_officer)

        self.assertEqual(response.data["ticket_cap"], 5)
        self.assertEqual(response.data["active_ticket_count"], 2)

    def test_an_officer_can_switch_availability_off_and_on(self):
        off = self.patch_availability(
            self.first_officer, {"is_available": False}
        )
        self.assertEqual(off.status_code, 200)
        self.assertFalse(off.data["is_available"])
        self.assertEqual(off.data["returned_ticket_numbers"], [])
        self.assertFalse(
            ResolverAvailability.objects.get(user=self.first_officer).is_available
        )

        on = self.patch_availability(self.first_officer, {"is_available": True})
        self.assertEqual(on.status_code, 200)
        self.assertTrue(on.data["is_available"])
        self.assertTrue(
            ResolverAvailability.objects.get(user=self.first_officer).is_available
        )

    def test_switching_availability_never_changes_the_cap(self):
        self.set_availability(self.first_officer, ticket_cap=4)

        self.patch_availability(self.first_officer, {"is_available": False})

        self.assertEqual(
            ResolverAvailability.objects.get(user=self.first_officer).ticket_cap,
            4,
        )

    def test_invalid_payloads_are_rejected(self):
        for payload in ({}, {"is_available": "maybe"}):
            response = self.patch_availability(self.first_officer, payload)
            self.assertEqual(response.status_code, 400)

    def test_only_campus_action_officers_can_use_it(self):
        for user in (self.supervisor, self.requester):
            self.assertEqual(self.get_availability(user).status_code, 403)
            self.assertEqual(
                self.patch_availability(user, {"is_available": False}).status_code,
                403,
            )

        self.client.force_authenticate(None)
        response = self.client.get(reverse("resolver-availability"))
        self.assertIn(response.status_code, (401, 403))

    def test_going_unavailable_returns_unaccepted_unstarted_tickets(self):
        tagged = self.make_incident(
            assigned_to=self.first_officer, auto_assigned=True
        )
        reassigned = self.make_incident(assigned_to=self.first_officer)
        service = self.make_service(
            assigned_to=self.first_officer,
            auto_assigned=True,
            status="SUBMITTED",
        )
        accepted = self.make_incident(
            assigned_to=self.first_officer,
            accepted_at=timezone.now(),
            status="IN_PROGRESS",
        )
        in_progress = self.make_incident(
            assigned_to=self.first_officer, status="IN_PROGRESS"
        )
        colleague = self.make_incident(
            assigned_to=self.second_officer, auto_assigned=True
        )

        response = self.patch_availability(
            self.first_officer, {"is_available": False}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.data["returned_ticket_numbers"]),
            {
                tagged.ticket_number,
                reassigned.ticket_number,
                service.ticketNumber,
            },
        )
        everyone = {o.pk for o in self.officers}
        for ticket in (tagged, reassigned, service):
            ticket.refresh_from_db()
            self.assertIsNone(ticket.assigned_to)
            self.assertFalse(ticket.auto_assigned)
            self.assertIn("Returned to the queue", ticket.routing_reason)
            self.assertEqual(self.suggested_ids(ticket), everyone)
        for ticket in (accepted, in_progress):
            ticket.refresh_from_db()
            self.assertEqual(ticket.assigned_to, self.first_officer)
        colleague.refresh_from_db()
        self.assertEqual(colleague.assigned_to, self.second_officer)
        self.assertTrue(colleague.auto_assigned)

    def test_returning_a_ticket_is_audited_and_the_team_is_told(self):
        tagged = self.make_incident(
            assigned_to=self.first_officer, auto_assigned=True
        )

        self.patch_availability(self.first_officer, {"is_available": False})

        entry = TicketAuditEntry.objects.get(
            incident=tagged,
            action=TicketAuditEntry.ACTION_RETURNED_TO_QUEUE,
        )
        self.assertEqual(entry.actor, self.first_officer)
        self.assertEqual(entry.field, "assigned_to")
        self.assertEqual(entry.old_value, "first.officer")
        self.assertEqual(entry.new_value, "")
        self.assertIn("unavailable", entry.reason)

        for officer in (self.second_officer, self.third_officer):
            note = Notification.objects.get(
                user=officer,
                ticket_number=tagged.ticket_number,
                title__contains="waiting",
            )
            self.assertIn("returned to the queue", note.message)
        self.assertFalse(
            Notification.objects.filter(
                user=self.first_officer,
                ticket_number=tagged.ticket_number,
                title__contains="waiting",
            ).exists()
        )

    def test_a_returned_ticket_can_be_picked_by_a_colleague(self):
        tagged = self.make_incident(
            assigned_to=self.first_officer, auto_assigned=True
        )
        self.patch_availability(self.first_officer, {"is_available": False})

        response = self.self_assign(self.second_officer, tagged.ticket_number)

        self.assertEqual(response.status_code, 200)
        tagged.refresh_from_db()
        self.assertEqual(tagged.assigned_to, self.second_officer)
        self.assertEqual(self.suggested_ids(tagged), set())

    def test_going_unavailable_twice_does_not_return_later_assignments(self):
        self.patch_availability(self.first_officer, {"is_available": False})
        ticket = self.make_incident(assigned_to=self.first_officer)

        response = self.patch_availability(
            self.first_officer, {"is_available": False}
        )

        self.assertEqual(response.data["returned_ticket_numbers"], [])
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.first_officer)

    def test_becoming_available_returns_nothing(self):
        ticket = self.make_incident(
            assigned_to=self.first_officer, auto_assigned=True
        )

        response = self.patch_availability(
            self.first_officer, {"is_available": True}
        )

        self.assertEqual(response.data["returned_ticket_numbers"], [])
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to, self.first_officer)

    def test_new_tickets_skip_an_officer_who_went_unavailable(self):
        self.patch_availability(self.first_officer, {"is_available": False})

        incident = self.make_incident()

        self.assertEqual(
            auto_assign(KIND_INCIDENT, incident), self.second_officer
        )