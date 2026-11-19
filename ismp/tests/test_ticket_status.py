from datetime import timedelta
from types import SimpleNamespace

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APITestCase

from ismp.audit import record_status_change
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Notification,
    ServiceRequest,
    SlaDefaultTarget,
    SLATarget,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)
from ismp.serializers import IncidentSerializer, TicketSerializer
from ismp.sla_calendar import add_working_time
from ismp.sla_config import load_calendar
from ismp.ticket_status import KIND_INCIDENT, notify_requester
from ismp.views import _track_incident, _track_service_request

User = get_user_model()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class TicketStatusUpdateTests(APITestCase):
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
            "officer", "Campus Action Officer", cls.campus, cls.department
        )

    def setUp(self):
        self.client.force_authenticate(self.officer)

    def make_incident(self, **overrides):
        fields = {
            "requester": self.requester,
            "department": self.department,
            "category": self.category,
            "subcategory": self.subcategory,
            "campus": self.campus,
            "title": "Broken light",
            "location": "Block A",
            "description": "The light is out.",
            "priority": "P3",
            "sla": "24 hours",
            "ticket_number": "INC-20261024-0001",
            "assigned_to": self.officer,
            "accepted_at": timezone.now(),
        }
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def make_service(self, **overrides):
        fields = {
            "ticket_type": "SERVICE",
            "status": "OPEN",
            "requester": self.requester,
            "department": self.department,
            "campus": self.campus,
            "category": "Electrical",
            "title": "Fit a socket",
            "description": "Please fit a socket.",
            "reportedBy": "requester",
            "assigned_to": self.officer,
            "accepted_at": timezone.now(),
        }
        fields.update(overrides)
        return ServiceRequest.objects.create(**fields)

    def patch(self, ticket_number, **payload):
        url = reverse("ticket-status-update", args=[ticket_number])
        return self.client.patch(url, payload, format="json")

    def test_incident_serializer_includes_the_sla_clock_fields(self):
        incident = self.make_incident(
            sla_due_at=timezone.now() + timedelta(days=3),
            sla_target_minutes=1440,
        )

        data = IncidentSerializer(
            incident, context={"include_sla": True}
        ).data

        self.assertEqual(data["sla_target_minutes"], 1440)
        self.assertEqual(data["sla_clock"], "running")
        self.assertFalse(data["sla_paused"])
        self.assertGreater(data["sla_remaining_minutes"], 0)
        self.assertIsNotNone(data["sla_percent_elapsed"])

    def test_incident_serializer_shows_a_paused_clock(self):
        incident = self.make_incident(
            status="PENDING_PARTS",
            sla_due_at=timezone.now() - timedelta(days=1),
            sla_target_minutes=240,
            sla_paused_at=timezone.now(),
            sla_remaining_seconds=3600,
        )

        data = IncidentSerializer(
            incident, context={"include_sla": True}
        ).data

        self.assertEqual(data["sla_clock"], "paused")
        self.assertTrue(data["sla_paused"])
        self.assertEqual(data["sla_remaining_minutes"], 60)
        self.assertEqual(data["sla_percent_elapsed"], 75.0)

    def test_incident_serializer_without_a_deadline_has_no_clock(self):
        incident = self.make_incident()

        data = IncidentSerializer(
            incident, context={"include_sla": True}
        ).data

        self.assertIsNone(data["sla_clock"])
        self.assertIsNone(data["sla_remaining_minutes"])
        self.assertFalse(data["sla_paused"])

    def test_incident_detail_exposes_resolution_and_closure_fields(self):
        resolved_at = timezone.now()
        incident = self.make_incident(
            status="RESOLVED",
            resolution_summary="Replaced the lamp.",
            resolved_at=resolved_at,
        )
        admin_user = User.objects.create_user(
            username="incident_detail_admin",
            password="test-password",
            is_staff=True,
        )
        self.client.force_authenticate(admin_user)

        response = self.client.get(
            reverse("incident-details", args=[incident.ticket_number])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["resolution_summary"], "Replaced the lamp."
        )
        self.assertEqual(
            parse_datetime(response.data["resolved_at"]), resolved_at
        )
        self.assertEqual(
            response.data["closure_deadline_at"],
            resolved_at + timedelta(hours=48),
        )
        self.assertIsNone(response.data["closure_reminder_sent_at"])
        self.assertIsNone(response.data["closed_at"])

    def test_resolution_fields_are_read_only_in_ticket_serializers(self):
        for serializer_class in (IncidentSerializer, TicketSerializer):
            serializer = serializer_class()
            for field in ("resolution_summary", "resolved_at"):
                with self.subTest(serializer=serializer_class, field=field):
                    self.assertTrue(serializer.fields[field].read_only)

    def test_non_resolved_and_closed_incidents_have_no_closure_deadline(self):
        for ticket_status in ("OPEN", "CLOSED"):
            incident = self.make_incident(
                ticket_number=f"INC-20261024-{ticket_status}",
                status=ticket_status,
                resolved_at=timezone.now(),
            )
            data = IncidentSerializer(incident).data
            with self.subTest(status=ticket_status):
                self.assertIsNone(data["closure_deadline_at"])

    def test_a_requester_sees_only_the_expected_date(self):
        incident = self.make_incident(
            sla_due_at=timezone.now() + timedelta(days=3),
            sla_target_minutes=1440,
        )

        data = IncidentSerializer(incident).data

        for field in (
            "sla_clock",
            "sla_remaining_minutes",
            "sla_percent_elapsed",
            "sla_target_minutes",
        ):
            self.assertNotIn(field, data)
        self.assertIsNotNone(data["sla_due_at"])
        self.assertFalse(data["sla_paused"])

    def test_a_requester_does_not_see_the_date_while_on_hold(self):
        incident = self.make_incident(
            status="PENDING_PARTS",
            sla_due_at=timezone.now() - timedelta(days=1),
            sla_target_minutes=240,
            sla_paused_at=timezone.now(),
            sla_remaining_seconds=3600,
        )

        data = IncidentSerializer(incident).data

        self.assertIsNone(data["sla_due_at"])
        self.assertTrue(data["sla_paused"])
        self.assertNotIn("sla_remaining_minutes", data)

    def test_incident_moves_to_in_progress_and_requester_is_notified(self):
        incident = self.make_incident()
        response = self.patch(incident.ticket_number, status="IN_PROGRESS")
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "IN_PROGRESS")
        transition = TicketAuditEntry.objects.get(
            incident=incident,
            action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        )
        self.assertEqual(transition.old_value, "OPEN")
        self.assertEqual(transition.new_value, "IN_PROGRESS")
        self.assertEqual(transition.created_at, incident.updated_at)
        note = Notification.objects.get(
            user=self.requester, ticket_number=incident.ticket_number
        )
        self.assertIn("In Progress", note.title)

    def test_service_request_moves_to_pending_parts(self):
        ticket = self.make_service()
        response = self.patch(
            ticket.ticketNumber,
            status="PENDING_PARTS",
            hold_reason="A replacement part is needed.",
        )
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "PENDING_PARTS")
        transition = TicketAuditEntry.objects.get(
            service_request=ticket,
            action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        )
        self.assertEqual(transition.reason, "A replacement part is needed.")

    def test_entering_pending_parts_requires_a_nonblank_reason(self):
        for reason in (None, "", "   "):
            with self.subTest(reason=reason):
                ticket = self.make_service()
                payload = {"status": "PENDING_PARTS"}
                if reason is not None:
                    payload["hold_reason"] = reason
                response = self.patch(ticket.ticketNumber, **payload)
                self.assertEqual(response.status_code, 400)
                self.assertIn("hold_reason", response.data)
                ticket.refresh_from_db()
                self.assertEqual(ticket.status, "OPEN")
                self.assertFalse(
                    TicketAuditEntry.objects.filter(
                        service_request=ticket,
                        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
                    ).exists()
                )


    def test_public_tracking_shows_the_expected_date_only(self):
        incident = self.make_incident(
            sla_due_at=timezone.now() + timedelta(days=2),
            sla_target_minutes=1440,
        )

        payload = _track_incident(incident.ticket_number)

        self.assertIsNotNone(payload["sla_due_at"])
        self.assertFalse(payload["sla_paused"])
        for field in (
            "sla_clock",
            "sla_remaining_minutes",
            "sla_percent_elapsed",
            "sla_target_minutes",
        ):
            self.assertNotIn(field, payload)

    def test_public_tracking_hides_the_date_while_on_hold(self):
        incident = self.make_incident(
            status="PENDING_PARTS",
            sla_due_at=timezone.now() - timedelta(days=1),
            sla_paused_at=timezone.now(),
            sla_remaining_seconds=3600,
        )

        payload = _track_incident(incident.ticket_number)

        self.assertIsNone(payload["sla_due_at"])
        self.assertTrue(payload["sla_paused"])

    def test_service_request_tracking_shows_the_expected_date(self):
        ticket = self.make_service(
            status="IN_PROGRESS",
            urgency="HIGH",
            sla_due_at=timezone.now() + timedelta(days=1),
            sla_target_minutes=480,
        )

        payload = _track_service_request(ticket.ticketNumber)

        self.assertIsNotNone(payload["sla_due_at"])
        self.assertNotIn("sla_remaining_minutes", payload)

    def test_resolving_requires_a_summary(self):
        incident = self.make_incident()
        for payload in (
            {"status": "RESOLVED"},
            {"status": "RESOLVED", "resolution_summary": "   "},
        ):
            response = self.patch(incident.ticket_number, **payload)
            self.assertEqual(response.status_code, 400)
            self.assertIn("resolution_summary", response.data)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")
        self.assertFalse(
            Notification.objects.filter(
                ticket_number=incident.ticket_number
            ).exists()
        )

    def test_resolving_stores_summary_and_notifies(self):
        ticket = self.make_service()
        response = self.patch(
            ticket.ticketNumber,
            status="RESOLVED",
            resolution_summary="Socket fitted.",
        )
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "RESOLVED")
        self.assertEqual(ticket.resolution_summary, "Socket fitted.")
        self.assertIsNotNone(ticket.resolved_at)
        self.assertEqual(
            response.data["closure_deadline_at"],
            ticket.resolved_at + timedelta(hours=48),
        )
        transition = TicketAuditEntry.objects.get(
            service_request=ticket,
            action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        )
        self.assertEqual(transition.old_value, "OPEN")
        self.assertEqual(transition.new_value, "RESOLVED")
        self.assertEqual(transition.created_at, ticket.resolved_at)
        note = Notification.objects.get(
            user=self.requester, ticket_number=ticket.ticketNumber
        )
        self.assertIn("Socket fitted.", note.message)

    def test_status_change_is_recorded_in_the_audit_trail(self):
        incident = self.make_incident()
        self.patch(incident.ticket_number, status="IN_PROGRESS")

        entry = TicketAuditEntry.objects.get(incident=incident)
        self.assertEqual(entry.action, "STATUS_CHANGED")
        self.assertEqual(entry.field, "status")
        self.assertEqual(entry.old_value, "OPEN")
        self.assertEqual(entry.new_value, "IN_PROGRESS")
        self.assertEqual(entry.actor, self.officer)

    def test_service_request_status_change_is_audited(self):
        ticket = self.make_service()
        self.patch(
            ticket.ticketNumber,
            status="PENDING_PARTS",
            hold_reason="Waiting for the replacement socket to arrive.",
        )

        entry = TicketAuditEntry.objects.get(service_request=ticket)
        self.assertEqual(entry.new_value, "PENDING_PARTS")

    def test_rejected_status_change_leaves_no_audit_entry(self):
        incident = self.make_incident()
        response = self.patch(incident.ticket_number, status="RESOLVED")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            TicketAuditEntry.objects.filter(incident=incident).exists()
        )

    def test_reopening_a_resolved_ticket_is_audited(self):
        incident = self.make_incident()
        self.patch(
            incident.ticket_number,
            status="RESOLVED",
            resolution_summary="Replaced the bulb.",
        )
        self.patch(incident.ticket_number, status="IN_PROGRESS")

        entries = TicketAuditEntry.objects.filter(incident=incident)
        self.assertEqual(
            [(e.old_value, e.new_value) for e in entries],
            [("OPEN", "RESOLVED"), ("RESOLVED", "IN_PROGRESS")],
        )

    def test_reopening_incident_starts_new_sla_episode_and_preserves_history(self):
        target = SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=90,
            is_active=True,
        )
        stale_deadline = timezone.now() - timedelta(days=1)
        incident = self.make_incident(
            status="RESOLVED",
            resolved_at=timezone.now(),
            sla_due_at=stale_deadline,
        )
        previous_event = IncidentSlaEscalation.objects.create(
            incident=incident,
            episode=incident.sla_escalation_episode,
            event_type=IncidentSlaEscalation.EVENT_BREACHED,
            acknowledged_at=timezone.now() - timedelta(hours=1),
            acknowledged_by=self.officer,
        )
        before_reopening = timezone.now()

        response = self.patch(
            incident.ticket_number,
            status="IN_PROGRESS",
        )

        after_reopening = timezone.now()
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "IN_PROGRESS")
        self.assertIsNone(incident.resolved_at)
        self.assertEqual(incident.sla_escalation_episode, 2)
        calendar = load_calendar()
        budget = timedelta(minutes=target.target_minutes)
        self.assertGreaterEqual(
            incident.sla_due_at,
            add_working_time(before_reopening, budget, calendar),
        )
        self.assertLessEqual(
            incident.sla_due_at,
            add_working_time(after_reopening, budget, calendar),
        )
        self.assertEqual(incident.sla_target_minutes, 90)
        self.assertEqual(
            incident.sla_due_at,
            add_working_time(incident.updated_at, budget, calendar),
        )
        previous_event.refresh_from_db()
        self.assertEqual(previous_event.episode, 1)
        self.assertEqual(
            previous_event.acknowledged_by,
            self.officer,
        )
        self.assertIsNotNone(previous_event.acknowledged_at)
        self.assertTrue(
            IncidentSlaEscalation.objects.filter(pk=previous_event.pk).exists()
        )

    def test_resolving_ends_unpicked_period_and_reopening_starts_a_new_one(self):
        old_timer = timezone.now() - timedelta(minutes=10)
        incident = self.make_incident(
            status="IN_PROGRESS",
            assigned_to=None,
            accepted_at=None,
            unpicked_since=old_timer,
        )

        resolved = self.patch(
            incident.ticket_number,
            status="RESOLVED",
            resolution_summary="Work completed.",
        )
        self.assertEqual(resolved.status_code, 200)
        incident.refresh_from_db()
        self.assertIsNone(incident.unpicked_since)
        self.assertEqual(incident.unpicked_episode, 2)

        reopened = self.patch(
            incident.ticket_number,
            status="IN_PROGRESS",
        )
        self.assertEqual(reopened.status_code, 200)
        incident.refresh_from_db()
        self.assertGreater(incident.unpicked_since, old_timer)
        self.assertEqual(incident.unpicked_episode, 3)

    def test_reopening_incident_with_inactive_target_uses_the_default(
        self,
    ):
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=90,
            is_active=False,
        )
        incident = self.make_incident(
            status="RESOLVED",
            resolved_at=timezone.now(),
            sla_due_at=timezone.now() + timedelta(days=3),
        )

        response = self.patch(
            incident.ticket_number,
            status="IN_PROGRESS",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        # The inactive target is ignored; the P3 default (1440) applies.
        self.assertEqual(incident.sla_target_minutes, 450)
        self.assertIsNotNone(incident.sla_due_at)
        self.assertEqual(incident.sla_escalation_episode, 2)

    def test_reopening_with_no_target_and_no_default_clears_the_deadline(self):
        SlaDefaultTarget.objects.filter(priority="P3").delete()
        incident = self.make_incident(
            status="RESOLVED",
            resolved_at=timezone.now(),
            sla_due_at=timezone.now() + timedelta(days=3),
        )

        response = self.patch(incident.ticket_number, status="IN_PROGRESS")

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertIsNone(incident.sla_due_at)

    def test_moving_to_pending_parts_pauses_the_sla_clock(self):
        incident = self.make_incident(
            status="IN_PROGRESS",
            sla_due_at=timezone.now() + timedelta(days=3),
        )

        response = self.patch(
            incident.ticket_number,
            status="PENDING_PARTS",
            hold_reason="Waiting for parts",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertIsNotNone(incident.sla_paused_at)
        self.assertIsNotNone(incident.sla_remaining_seconds)

    def test_leaving_pending_resumes_the_sla_clock(self):
        incident = self.make_incident(
            status="PENDING_PARTS",
            sla_due_at=timezone.now() - timedelta(days=1),
            sla_paused_at=timezone.now(),
            sla_remaining_seconds=3600,
        )

        response = self.patch(incident.ticket_number, status="IN_PROGRESS")

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertIsNone(incident.sla_paused_at)
        self.assertIsNone(incident.sla_remaining_seconds)
        self.assertGreater(incident.sla_due_at, timezone.now())

    def test_other_statuses_are_rejected(self):
        incident = self.make_incident()
        for value in ("OPEN", "CLOSED", "PENDING", "NONSENSE"):
            with self.subTest(status=value):
                response = self.patch(incident.ticket_number, status=value)
                self.assertEqual(response.status_code, 400)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")

    def test_only_roles_that_work_tickets_can_update(self):
        incident = self.make_incident()
        head = make_user(
            "head",
            "Department Head",
            self.campus,
            self.department,
        )
        for user in (self.requester, head, None):
            with self.subTest(user=user):
                self.client.force_authenticate(user)
                response = self.patch(
                    incident.ticket_number, status="IN_PROGRESS"
                )
                self.assertIn(response.status_code, (401, 403))
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")

    def test_a_supervisor_and_an_administrator_can_update_a_picked_up_ticket(self):
        for role in ("Department Supervisor", "Administrator"):
            with self.subTest(role=role):
                incident = self.make_incident(
                    ticket_number=f"INC-20261024-{role[:3].upper()}1",
                    assigned_to=self.officer,
                    accepted_at=timezone.now(),
                )
                user = make_user(
                    f"works.{role[:3].lower()}",
                    role,
                    self.campus,
                    self.department,
                )
                self.client.force_authenticate(user)
                response = self.patch(
                    incident.ticket_number,
                    status="RESOLVED",
                    resolution_summary="Fixed on site.",
                )
                self.assertEqual(response.status_code, 200)
                incident.refresh_from_db()
                self.assertEqual(incident.status, "RESOLVED")

    def test_tickets_outside_the_officers_scope_are_not_found(self):
        other_campus = self.make_incident(
            campus=self.other_campus, ticket_number="INC-20261024-0002"
        )
        other_department = self.make_service(
            department=self.other_department
        )
        for number in (
            other_campus.ticket_number,
            other_department.ticketNumber,
            "INC-20261024-9999",
        ):
            with self.subTest(ticket=number):
                response = self.patch(number, status="IN_PROGRESS")
                self.assertEqual(response.status_code, 404)

    def test_locked_and_unchanged_statuses_conflict(self):
        closed = self.make_incident(status="CLOSED")
        awaiting = self.make_service(status="PENDING_APPROVAL")
        unchanged = self.make_incident(
            status="IN_PROGRESS", ticket_number="INC-20261024-0002"
        )
        for number in (
            closed.ticket_number,
            awaiting.ticketNumber,
            unchanged.ticket_number,
        ):
            with self.subTest(ticket=number):
                response = self.patch(number, status="IN_PROGRESS")
                self.assertEqual(response.status_code, 409)

    def test_reopening_a_resolved_ticket_clears_resolved_at(self):
        incident = self.make_incident(
            status="RESOLVED",
            resolution_summary="Replaced the bulb.",
            resolved_at=timezone.now(),
        )
        response = self.patch(incident.ticket_number, status="IN_PROGRESS")
        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "IN_PROGRESS")
        self.assertIsNone(incident.resolved_at)

    def test_requester_who_opted_out_is_not_notified(self):
        UserProfile.objects.filter(user=self.requester).update(
            notify_ticket_updates=False
        )
        incident = self.make_incident()
        response = self.patch(incident.ticket_number, status="IN_PROGRESS")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            Notification.objects.filter(
                ticket_number=incident.ticket_number
            ).exists()
        )

    def test_anonymous_incident_has_nobody_to_notify(self):
        incident = self.make_incident(requester=None)
        before = Notification.objects.count()
        response = self.patch(incident.ticket_number, status="IN_PROGRESS")
        self.assertEqual(response.status_code, 200)
        # A report made without signing in has no account, so no notification
        # is made up for a stand-in user.
        self.assertEqual(Notification.objects.count(), before)
        self.assertFalse(
            Notification.objects.filter(
                ticket_number=incident.ticket_number
            ).exists()
        )

    def test_repeated_notification_call_for_one_transition_is_idempotent(self):
        incident = self.make_incident(status="IN_PROGRESS")
        transition_at = timezone.now()
        record_status_change(
            KIND_INCIDENT,
            incident,
            self.officer,
            "OPEN",
            "IN_PROGRESS",
            transition_at,
        )

        notify_requester(
            KIND_INCIDENT,
            incident,
            "IN_PROGRESS",
            "",
            transition_at=transition_at,
        )
        notify_requester(
            KIND_INCIDENT,
            incident,
            "IN_PROGRESS",
            "",
            transition_at=transition_at,
        )

        self.assertEqual(
            Notification.objects.filter(
                user=self.requester,
                ticket_number=incident.ticket_number,
            ).count(),
            1,
        )

    def test_incident_admin_status_change_notifies_requester(self):
        incident = self.make_incident()
        incident.status = "CLOSED"
        request = RequestFactory().post("/admin/ismp/incident/")
        request.user = self.officer
        form = SimpleNamespace(cleaned_data={"hold_reason": ""})

        admin.site._registry[Incident].save_model(
            request,
            incident,
            form,
            change=True,
        )

        notification = Notification.objects.get(
            user=self.requester,
            ticket_number=incident.ticket_number,
        )
        self.assertIn("Closed", notification.title)

    def test_tracking_shows_the_pending_parts_message(self):
        incident = self.make_incident()
        self.patch(
            incident.ticket_number,
            status="PENDING_PARTS",
            hold_reason="Replacement parts are being sourced.",
        )
        response = self.client.get(
            reverse("track-ticket", args=[incident.ticket_number])
        )
        self.assertEqual(response.data["status"], "PENDING_PARTS")
        self.assertIn("parts", response.data["progress_message"])

    def test_status_cannot_be_changed_on_a_ticket_nobody_has_picked_up(self):
        incident = self.make_incident(assigned_to=None, accepted_at=None)

        response = self.patch(incident.ticket_number, status="IN_PROGRESS")

        self.assertEqual(response.status_code, 409)
        self.assertIn("Pick up or accept", response.data["detail"])
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")
        self.assertFalse(
            TicketAuditEntry.objects.filter(incident=incident).exists()
        )

    def test_status_cannot_be_changed_on_an_assigned_but_unaccepted_ticket(
        self,
    ):
        incident = self.make_incident(accepted_at=None)

        response = self.patch(incident.ticket_number, status="IN_PROGRESS")

        self.assertEqual(response.status_code, 409)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "OPEN")

    def test_status_cannot_be_changed_on_an_unpicked_service_request(self):
        ticket = self.make_service(assigned_to=None, accepted_at=None)

        response = self.patch(ticket.ticketNumber, status="IN_PROGRESS")

        self.assertEqual(response.status_code, 409)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "OPEN")

    def test_a_started_ticket_without_an_assignee_can_still_be_updated(self):
        incident = self.make_incident(
            assigned_to=None, accepted_at=None, status="IN_PROGRESS"
        )

        response = self.patch(
            incident.ticket_number,
            status="PENDING_PARTS",
            hold_reason="Waiting for a part.",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.status, "PENDING_PARTS")

    def test_service_request_pending_parts_pauses_the_sla_clock(self):
        ticket = self.make_service(
            status="IN_PROGRESS",
            urgency="CRITICAL",
            sla_due_at=timezone.now() + timedelta(days=3),
            sla_target_minutes=240,
        )

        response = self.patch(
            ticket.ticketNumber,
            status="PENDING_PARTS",
            hold_reason="Waiting for parts",
        )

        self.assertEqual(response.status_code, 200, response.content)
        ticket.refresh_from_db()
        self.assertIsNotNone(ticket.sla_paused_at)
        self.assertIsNotNone(ticket.sla_remaining_seconds)

    def test_service_request_leaving_pending_parts_resumes_the_clock(self):
        ticket = self.make_service(
            status="PENDING_PARTS",
            urgency="CRITICAL",
            sla_due_at=timezone.now() - timedelta(days=1),
            sla_target_minutes=240,
            sla_paused_at=timezone.now(),
            sla_remaining_seconds=3600,
        )

        response = self.patch(ticket.ticketNumber, status="IN_PROGRESS")

        self.assertEqual(response.status_code, 200, response.content)
        ticket.refresh_from_db()
        self.assertIsNone(ticket.sla_paused_at)
        self.assertIsNone(ticket.sla_remaining_seconds)
        self.assertGreater(ticket.sla_due_at, timezone.now())