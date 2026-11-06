import itertools
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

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
from ismp.ticket_closure import (
    close_ticket,
    due_for_closure,
    send_closure_reminder,
)
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE

User = get_user_model()
COMMAND = "close_resolved_tickets"
COMMAND_MODULE = "ismp.management.commands.close_resolved_tickets"


def hours_ago(hours):
    return timezone.now() - timedelta(hours=hours)


class ResolvedTicketClosureTests(TestCase):
    numbers = itertools.count(1)

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.category = Category.objects.create(
            department=cls.department, name="Electrical"
        )
        cls.subcategory = Subcategory.objects.create(
            category=cls.category,
            name="Lighting",
            priority="P3",
            sla="24 hours",
        )
        cls.requester = User.objects.create_user("requester", password="x")
        UserProfile.objects.create(user=cls.requester, role="Staff")

    def make_incident(self, resolved_hours=None, **overrides):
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
            "ticket_number": f"INC-20261106-{next(self.numbers):04d}",
            "status": "RESOLVED",
            "resolution_summary": "Replaced the bulb.",
        }
        if resolved_hours is not None:
            fields["resolved_at"] = hours_ago(resolved_hours)
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def make_service(self, resolved_hours=None, **overrides):
        fields = {
            "ticket_type": "SERVICE",
            "status": "RESOLVED",
            "requester": self.requester,
            "department": self.department,
            "campus": self.campus,
            "category": "Electrical",
            "title": "Fit a socket",
            "description": "Please fit a socket.",
            "reportedBy": "requester",
            "resolution_summary": "Socket fitted.",
        }
        if resolved_hours is not None:
            fields["resolved_at"] = hours_ago(resolved_hours)
        fields.update(overrides)
        return ServiceRequest.objects.create(**fields)

    def run_job(self, *args):
        out = StringIO()
        call_command(COMMAND, *args, stdout=out)
        return out.getvalue()

    def reminders(self, ticket_number):
        return Notification.objects.filter(
            ticket_number=ticket_number, kind="reminder"
        )

    # Reminders

    def test_nothing_happens_before_24_hours(self):
        incident = self.make_incident(resolved_hours=23)
        self.run_job()
        incident.refresh_from_db()
        self.assertEqual(incident.status, "RESOLVED")
        self.assertIsNone(incident.closure_reminder_sent_at)
        self.assertFalse(
            Notification.objects.filter(
                ticket_number=incident.ticket_number
            ).exists()
        )

    def test_reminder_is_sent_once_between_24_and_48_hours(self):
        incident = self.make_incident(resolved_hours=25)
        updated_before = incident.updated_at
        self.run_job()
        self.run_job()
        incident.refresh_from_db()
        self.assertEqual(incident.status, "RESOLVED")
        self.assertIsNotNone(incident.closure_reminder_sent_at)
        self.assertEqual(self.reminders(incident.ticket_number).count(), 1)
        self.assertEqual(incident.updated_at, updated_before)

    def test_service_request_gets_one_reminder(self):
        ticket = self.make_service(resolved_hours=30)
        self.run_job()
        self.run_job()
        self.assertEqual(self.reminders(ticket.ticketNumber).count(), 1)

    def test_no_reminder_once_past_the_deadline(self):
        incident = self.make_incident(resolved_hours=49)
        self.run_job()
        self.assertFalse(self.reminders(incident.ticket_number).exists())
        incident.refresh_from_db()
        self.assertEqual(incident.status, "CLOSED")

    def test_ticket_resolved_again_after_a_reopen_gets_a_new_reminder(self):
        incident = self.make_incident(
            resolved_hours=25, closure_reminder_sent_at=hours_ago(60)
        )
        self.run_job()
        self.assertEqual(self.reminders(incident.ticket_number).count(), 1)

    def test_opted_out_requester_gets_no_reminder_but_it_is_not_retried(self):
        UserProfile.objects.filter(user=self.requester).update(
            notify_reminders=False
        )
        incident = self.make_incident(resolved_hours=25)
        self.run_job()
        incident.refresh_from_db()
        self.assertIsNotNone(incident.closure_reminder_sent_at)
        self.assertFalse(self.reminders(incident.ticket_number).exists())

    # Automatic closure

    def test_incident_closes_after_48_hours(self):
        due = timezone.now() + timedelta(days=1)
        incident = self.make_incident(resolved_hours=49, sla_due_at=due)
        self.run_job()
        incident.refresh_from_db()
        self.assertEqual(incident.status, "CLOSED")
        self.assertIsNotNone(incident.closed_at)
        self.assertEqual(incident.sla_due_at, due)
        entry = TicketAuditEntry.objects.get(
            incident=incident, action=TicketAuditEntry.ACTION_AUTO_CLOSED
        )
        self.assertIsNone(entry.actor)
        self.assertEqual(entry.old_value, "RESOLVED")
        self.assertEqual(entry.new_value, "CLOSED")
        note = Notification.objects.get(
            user=self.requester, ticket_number=incident.ticket_number
        )
        self.assertIn("closed automatically", note.message)

    def test_service_request_closes_after_48_hours(self):
        ticket = self.make_service(resolved_hours=72)
        self.run_job()
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "CLOSED")
        self.assertIsNotNone(ticket.closed_at)
        self.assertTrue(
            TicketAuditEntry.objects.filter(
                service_request=ticket,
                action=TicketAuditEntry.ACTION_AUTO_CLOSED,
            ).exists()
        )

    def test_not_closed_before_the_deadline(self):
        incident = self.make_incident(resolved_hours=47)
        self.run_job()
        incident.refresh_from_db()
        self.assertEqual(incident.status, "RESOLVED")

    def test_reopened_ticket_is_never_auto_closed(self):
        incident = self.make_incident(status="IN_PROGRESS")
        ticket = self.make_service(status="IN_PROGRESS")
        self.run_job()
        incident.refresh_from_db()
        ticket.refresh_from_db()
        self.assertEqual(incident.status, "IN_PROGRESS")
        self.assertEqual(ticket.status, "IN_PROGRESS")

    def test_already_closed_ticket_is_left_alone(self):
        closed_at = hours_ago(10)
        incident = self.make_incident(
            status="CLOSED", resolved_hours=100, closed_at=closed_at
        )
        self.run_job()
        incident.refresh_from_db()
        self.assertEqual(incident.closed_at, closed_at)
        self.assertFalse(
            TicketAuditEntry.objects.filter(incident=incident).exists()
        )

    def test_binned_ticket_is_skipped(self):
        incident = self.make_incident(
            resolved_hours=72, deleted_at=hours_ago(1)
        )
        self.run_job()
        incident.refresh_from_db()
        self.assertEqual(incident.status, "RESOLVED")

    def test_opted_out_requester_is_not_notified_but_ticket_closes(self):
        UserProfile.objects.filter(user=self.requester).update(
            notify_ticket_updates=False
        )
        incident = self.make_incident(resolved_hours=49)
        self.run_job()
        incident.refresh_from_db()
        self.assertEqual(incident.status, "CLOSED")
        self.assertFalse(
            Notification.objects.filter(
                ticket_number=incident.ticket_number
            ).exists()
        )

    # Repeat runs and dry run

    def test_repeated_runs_change_nothing_more(self):
        incident = self.make_incident(resolved_hours=49)
        for _ in range(3):
            self.run_job()
        self.assertEqual(
            TicketAuditEntry.objects.filter(
                incident=incident,
                action=TicketAuditEntry.ACTION_AUTO_CLOSED,
            ).count(),
            1,
        )
        self.assertEqual(
            Notification.objects.filter(
                ticket_number=incident.ticket_number
            ).count(),
            1,
        )

    def test_dry_run_reports_without_changing_anything(self):
        incident = self.make_incident(resolved_hours=49)
        reminder = self.make_incident(resolved_hours=25)
        output = self.run_job("--dry-run")
        self.assertIn("dry_run=True", output)
        self.assertIn("incidents_closed=1", output)
        self.assertIn("reminders_sent=1", output)
        incident.refresh_from_db()
        reminder.refresh_from_db()
        self.assertEqual(incident.status, "RESOLVED")
        self.assertIsNone(reminder.closure_reminder_sent_at)
        self.assertFalse(Notification.objects.exists())

    def test_one_failing_ticket_does_not_stop_the_job(self):
        first = self.make_incident(resolved_hours=49)
        second = self.make_incident(resolved_hours=50)
        real_close = close_ticket

        def flaky(kind, pk, **kwargs):
            if pk == first.pk:
                raise RuntimeError("boom")
            return real_close(kind, pk, **kwargs)

        with mock.patch(f"{COMMAND_MODULE}.close_ticket", flaky):
            output = self.run_job()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, "RESOLVED")
        self.assertEqual(second.status, "CLOSED")
        self.assertIn("errors=1", output)

    # Races between the job and the requester

    def test_ticket_reopened_after_the_job_listed_it_is_not_closed(self):
        incident = self.make_incident(resolved_hours=49)
        listed = due_for_closure(KIND_INCIDENT, timezone.now())
        self.assertEqual(listed, [incident.pk])
        Incident.objects.filter(pk=incident.pk).update(
            status="IN_PROGRESS", resolved_at=None
        )
        self.assertIsNone(
            close_ticket(KIND_INCIDENT, incident.pk, auto=True)
        )
        incident.refresh_from_db()
        self.assertEqual(incident.status, "IN_PROGRESS")

    def test_ticket_resolved_again_after_listing_is_not_closed_early(self):
        incident = self.make_incident(resolved_hours=49)
        Incident.objects.filter(pk=incident.pk).update(
            resolved_at=hours_ago(1)
        )
        self.assertIsNone(
            close_ticket(KIND_INCIDENT, incident.pk, auto=True)
        )
        self.assertFalse(send_closure_reminder(KIND_INCIDENT, incident.pk))

    def test_requester_confirmation_wins_over_the_job(self):
        incident = self.make_incident(resolved_hours=49)
        confirmed = close_ticket(
            KIND_INCIDENT, incident.pk, actor=self.requester
        )
        self.assertIsNotNone(confirmed)
        self.assertIsNone(
            close_ticket(KIND_INCIDENT, incident.pk, auto=True)
        )
        actions = list(
            TicketAuditEntry.objects.filter(incident=incident).values_list(
                "action", flat=True
            )
        )
        self.assertEqual(actions, [TicketAuditEntry.ACTION_STATUS_CHANGED])

    def test_requester_can_confirm_before_the_deadline(self):
        ticket = self.make_service(resolved_hours=1)
        closed = close_ticket(KIND_SERVICE, ticket.pk, actor=self.requester)
        self.assertIsNotNone(closed)
        entry = TicketAuditEntry.objects.get(service_request=ticket)
        self.assertEqual(entry.action, TicketAuditEntry.ACTION_STATUS_CHANGED)
        self.assertEqual(entry.actor, self.requester)
        self.assertEqual(
            (entry.old_value, entry.new_value), ("RESOLVED", "CLOSED")
        )

        # Closure facts and reopened indicator in the API

    def test_reopened_flag_and_filter_on_the_search_endpoint(self):
        from django.urls import reverse
        from rest_framework.test import APIClient

        from ismp.audit import record_audit

        officer = User.objects.create_user("officer", password="x")
        UserProfile.objects.create(
            user=officer,
            role="Campus Action Officer",
            campus=self.campus,
            department=self.department,
        )
        reopened = self.make_incident(status="IN_PROGRESS")
        record_audit(
            "incident", reopened, officer, "STATUS_CHANGED",
            field="status", old_value="RESOLVED", new_value="IN_PROGRESS",
        )
        by_requester = self.make_service(status="IN_PROGRESS")
        record_audit(
            "service", by_requester, self.requester, "REQUESTER_REOPENED",
            reason="Still broken.",
        )
        untouched = self.make_incident(status="IN_PROGRESS")

        client = APIClient()
        client.force_authenticate(officer)
        url = reverse("ticket-search")

        response = client.get(url, {"reopened": "true"})
        self.assertEqual(response.status_code, 200)
        numbers = {row["ticket_number"] for row in response.data["results"]}
        self.assertEqual(
            numbers, {reopened.ticket_number, by_requester.ticketNumber}
        )
        self.assertTrue(
            all(row["was_reopened"] for row in response.data["results"])
        )

        response = client.get(url, {"reopened": "false"})
        self.assertEqual(
            [row["ticket_number"] for row in response.data["results"]],
            [untouched.ticket_number],
        )

        response = client.get(url, {"reopened": "maybe"})
        self.assertEqual(response.status_code, 400)

    def test_closure_fields_while_awaiting_confirmation(self):
        from ismp.ticket_closure_info import closure_fields

        incident = self.make_incident(resolved_hours=30)
        fields = closure_fields(incident)
        self.assertEqual(
            fields["closure_deadline_at"],
            incident.resolved_at + timedelta(hours=48),
        )
        self.assertIsNone(fields["closure_reminder_sent_at"])
        self.assertIsNone(fields["closed_at"])

    def test_an_old_reminder_is_not_reported_after_a_new_resolution(self):
        from ismp.ticket_closure_info import closure_fields

        incident = self.make_incident(
            resolved_hours=2, closure_reminder_sent_at=hours_ago(60)
        )
        self.assertIsNone(
            closure_fields(incident)["closure_reminder_sent_at"]
        )

    def test_closed_by_tells_automatic_from_requester_closure(self):
        from ismp.ticket_closure_info import closed_by

        auto = self.make_incident(resolved_hours=49)
        by_requester = self.make_incident(resolved_hours=1)
        close_ticket(KIND_INCIDENT, auto.pk, auto=True)
        close_ticket(
            KIND_INCIDENT,
            by_requester.pk,
            actor=self.requester,
            requester_confirmed=True,
        )
        auto.refresh_from_db()
        by_requester.refresh_from_db()
        self.assertEqual(closed_by("incident", auto), "auto")
        self.assertEqual(closed_by("incident", by_requester), "requester")
        self.assertTrue(
            TicketAuditEntry.objects.filter(
                incident=by_requester, action="REQUESTER_CONFIRMED"
            ).exists()
        )

    def test_tracking_a_closed_service_request_has_a_message(self):
        from ismp.views import _track_service_request

        ticket = self.make_service(resolved_hours=72)
        self.run_job()
        payload = _track_service_request(ticket.ticketNumber)
        self.assertEqual(payload["status"], "CLOSED")
        self.assertIn("closed", payload["progress_message"])
        self.assertIsNotNone(payload["closed_at"])