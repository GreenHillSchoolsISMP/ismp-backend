from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APITestCase

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Notification,
    SLATarget,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)

User = get_user_model()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="test-password")
    UserProfile.objects.create(
        user=user,
        role=role,
        campus=campus,
        department=department,
    )
    return user


class SlaEscalationTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.other_department = Department.objects.create(name="ICT")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.other_campus = Campus.objects.create(name="Kampala")
        cls.category = Category.objects.create(
            department=cls.department,
            name="Electrical",
        )
        cls.subcategory = Subcategory.objects.create(
            category=cls.category,
            name="Lighting",
            priority="P3",
            sla="24 hours",
        )
        cls.supervisor = make_user(
            "sla.supervisor",
            "Department Supervisor",
            cls.campus,
            cls.department,
        )
        cls.other_supervisor = make_user(
            "sla.supervisor.two",
            "Department Supervisor",
            cls.campus,
            cls.department,
        )
        cls.other_campus_supervisor = make_user(
            "sla.supervisor.other.campus",
            "Department Supervisor",
            cls.other_campus,
            cls.department,
        )
        cls.other_department_supervisor = make_user(
            "sla.supervisor.other.department",
            "Department Supervisor",
            cls.campus,
            cls.other_department,
        )
        cls.officer = make_user(
            "sla.officer",
            "Campus Action Officer",
            cls.campus,
            cls.department,
        )
        cls.requester = make_user("sla.requester", "Staff")

    def setUp(self):
        self.client.force_authenticate(self.supervisor)
        self.ticket_number = 0

    def make_incident(self, **overrides):
        self.ticket_number += 1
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
            "ticket_number": f"INC-20261027-{self.ticket_number:04d}",
        }
        fields.update(overrides)
        return Incident.objects.create(**fields)

    def run_check(self, now):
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
        return output.getvalue(), errors.getvalue()

    def make_event(self, incident, event_type, **overrides):
        fields = {
            "incident": incident,
            "episode": incident.sla_escalation_episode,
            "event_type": event_type,
        }
        fields.update(overrides)
        return IncidentSlaEscalation.objects.create(**fields)

    def test_deadline_thresholds_create_at_risk_and_breached_events(self):
        now = timezone.now()
        outside_window = self.make_incident(
            sla_due_at=now + timedelta(minutes=61)
        )
        exactly_60_minutes = self.make_incident(
            sla_due_at=now + timedelta(minutes=60)
        )
        inside_window = self.make_incident(
            sla_due_at=now + timedelta(minutes=15)
        )
        exactly_due = self.make_incident(sla_due_at=now)
        overdue = self.make_incident(
            sla_due_at=now - timedelta(seconds=1)
        )

        self.run_check(now)

        self.assertFalse(outside_window.sla_escalations.exists())
        self.assertEqual(
            exactly_60_minutes.sla_escalations.get().event_type,
            IncidentSlaEscalation.EVENT_AT_RISK,
        )
        self.assertEqual(
            inside_window.sla_escalations.get().event_type,
            IncidentSlaEscalation.EVENT_AT_RISK,
        )
        self.assertEqual(
            exactly_due.sla_escalations.get().event_type,
            IncidentSlaEscalation.EVENT_BREACHED,
        )
        self.assertEqual(
            overdue.sla_escalations.get().event_type,
            IncidentSlaEscalation.EVENT_BREACHED,
        )

    def test_terminal_deleted_and_missing_deadline_incidents_are_ignored(self):
        now = timezone.now()
        resolved = self.make_incident(
            status="RESOLVED",
            sla_due_at=now - timedelta(minutes=1),
        )
        closed = self.make_incident(
            status="CLOSED",
            sla_due_at=now - timedelta(minutes=1),
        )
        missing_deadline = self.make_incident()
        deleted = self.make_incident(
            sla_due_at=now - timedelta(minutes=1),
            deleted_at=now,
        )

        self.run_check(now)

        for incident in (resolved, closed, missing_deadline, deleted):
            with self.subTest(incident=incident.ticket_number):
                self.assertFalse(incident.sla_escalations.exists())

    def test_at_risk_progresses_to_breached_once_and_alerts_only_matching_supervisors(self):
        now = timezone.now()
        incident = self.make_incident(sla_due_at=now + timedelta(minutes=5))

        self.run_check(now)
        self.run_check(now)
        first_event = incident.sla_escalations.get()
        self.assertEqual(first_event.event_type, IncidentSlaEscalation.EVENT_AT_RISK)
        self.assertEqual(
            Notification.objects.filter(sla_escalation=first_event).count(),
            2,
        )

        self.run_check(now + timedelta(minutes=5))

        events = list(incident.sla_escalations.order_by("event_type"))
        self.assertEqual(len(events), 2)
        self.assertSetEqual(
            {event.event_type for event in events},
            {
                IncidentSlaEscalation.EVENT_AT_RISK,
                IncidentSlaEscalation.EVENT_BREACHED,
            },
        )
        self.assertEqual(
            Notification.objects.filter(
                sla_escalation__incident=incident
            ).count(),
            4,
        )
        notified_users = set(
            Notification.objects.filter(
                sla_escalation__incident=incident
            ).values_list("user_id", flat=True)
        )
        self.assertSetEqual(
            notified_users,
            {self.supervisor.pk, self.other_supervisor.pk},
        )
        self.assertFalse(
            Notification.objects.filter(
                user__in=(
                    self.other_campus_supervisor,
                    self.other_department_supervisor,
                )
            ).exists()
        )

    def test_notification_failure_is_retried_without_duplicate_alerts(self):
        now = timezone.now()
        incident = self.make_incident(sla_due_at=now - timedelta(seconds=1))
        with patch(
            "ismp.management.commands.check_sla_escalations."
            "create_sla_escalation_notification",
            side_effect=RuntimeError("notification database failure"),
        ):
            output, errors = self.run_check(now)

        event = incident.sla_escalations.get()
        self.assertIsNone(event.notifications_sent_at)
        self.assertFalse(event.notifications.exists())
        self.assertIn("errors=1", output)
        self.assertIn("Could not notify supervisor", errors)

        self.run_check(now + timedelta(minutes=1))
        event.refresh_from_db()
        self.assertIsNotNone(event.notifications_sent_at)
        self.assertEqual(event.notifications.count(), 2)

        self.run_check(now + timedelta(minutes=2))
        self.assertEqual(event.notifications.count(), 2)

    def test_superseded_episode_does_not_send_pending_notifications(self):
        now = timezone.now()
        incident = self.make_incident(
            sla_due_at=now - timedelta(minutes=1),
        )
        stale_event = self.make_event(
            incident,
            IncidentSlaEscalation.EVENT_BREACHED,
        )
        Incident.objects.filter(pk=incident.pk).update(
            sla_escalation_episode=2,
            sla_due_at=now + timedelta(hours=2),
        )

        self.run_check(now)

        stale_event.refresh_from_db()
        self.assertIsNone(stale_event.notifications_sent_at)
        self.assertFalse(stale_event.notifications.exists())
        self.assertFalse(
            incident.sla_escalations.filter(episode=2).exists()
        )

    def test_missing_supervisors_leave_event_pending_for_notification_retry(self):
        now = timezone.now()
        empty_department = Department.objects.create(name="Boarding")
        empty_campus = Campus.objects.create(name="Entebbe")
        incident = self.make_incident(
            campus=empty_campus,
            department=empty_department,
            sla_due_at=now - timedelta(minutes=1),
        )

        with self.assertLogs(
            "ismp.management.commands.check_sla_escalations",
            level="WARNING",
        ) as captured_logs:
            output, errors = self.run_check(now)

        event = incident.sla_escalations.get()
        self.assertIsNone(event.notifications_sent_at)
        self.assertFalse(event.notifications.exists())
        self.assertIn("errors=1", output)
        self.assertEqual(errors, "")
        self.assertIn(
            "No active Department Supervisor",
            captured_logs.output[0],
        )

    def test_queue_is_supervisor_only_scoped_and_paginates(self):
        now = timezone.now()
        local = self.make_incident(sla_due_at=now - timedelta(minutes=1))
        foreign_campus = self.make_incident(
            campus=self.other_campus,
            sla_due_at=now - timedelta(minutes=1),
        )
        foreign_department = self.make_incident(
            department=self.other_department,
            sla_due_at=now - timedelta(minutes=1),
        )
        self.run_check(now)
        local_event = local.sla_escalations.get()
        foreign_campus.sla_escalations.get()
        foreign_department.sla_escalations.get()

        response = self.client.get(reverse("sla-escalation-queue"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        event_data = response.data["results"][0]
        self.assertEqual(event_data["id"], local_event.pk)
        self.assertEqual(event_data["incident_ticket_number"], local.ticket_number)
        self.assertEqual(event_data["event_type"], "BREACHED")
        self.assertEqual(event_data["incident_status"], "OPEN")
        self.assertFalse(event_data["acknowledged"])
        self.assertEqual(
            parse_datetime(event_data["sla_due_at"]),
            local.sla_due_at,
        )

        self.client.force_authenticate(self.officer)
        self.assertEqual(
            self.client.get(reverse("sla-escalation-queue")).status_code,
            403,
        )

    def test_missing_supervisor_scope_fails_closed(self):
        missing_scope = make_user(
            "sla.no.scope",
            "Department Supervisor",
        )
        self.client.force_authenticate(missing_scope)

        self.assertEqual(
            self.client.get(reverse("sla-escalation-queue")).status_code,
            403,
        )

    def test_acknowledgement_fails_closed_without_supervisor_scope(self):
        incident = self.make_incident(sla_due_at=timezone.now())
        event = self.make_event(
            incident,
            IncidentSlaEscalation.EVENT_BREACHED,
        )
        missing_scope = make_user(
            "sla.no.scope.ack",
            "Department Supervisor",
        )
        self.client.force_authenticate(missing_scope)

        response = self.client.post(
            reverse("sla-escalation-acknowledge", args=[event.pk])
        )

        self.assertEqual(response.status_code, 403)
        event.refresh_from_db()
        self.assertIsNone(event.acknowledged_at)

    def test_acknowledgement_is_scoped_audited_and_not_repeatable(self):
        incident = self.make_incident(sla_due_at=timezone.now())
        event = self.make_event(
            incident,
            IncidentSlaEscalation.EVENT_BREACHED,
        )
        endpoint = reverse("sla-escalation-acknowledge", args=[event.pk])

        first = self.client.post(endpoint)
        second = self.client.post(endpoint)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data["acknowledged_by_id"], self.supervisor.pk)
        self.assertEqual(second.status_code, 409)
        event.refresh_from_db()
        self.assertEqual(event.acknowledged_by, self.supervisor)
        self.assertIsNotNone(event.acknowledged_at)
        self.assertIsNotNone(event.notifications_sent_at)
        audit = TicketAuditEntry.objects.get(
            incident=incident,
            action=TicketAuditEntry.ACTION_SLA_ESCALATION_ACKNOWLEDGED,
        )
        self.assertEqual(audit.actor, self.supervisor)
        self.assertEqual(audit.field, "sla_escalation")
        self.assertIn(str(event.pk), audit.reason)

    def test_acknowledging_at_risk_does_not_ack_later_breach(self):
        now = timezone.now()
        incident = self.make_incident(sla_due_at=now + timedelta(minutes=1))
        self.run_check(now)
        at_risk = incident.sla_escalations.get()

        ack_response = self.client.post(
            reverse("sla-escalation-acknowledge", args=[at_risk.pk])
        )
        self.assertEqual(ack_response.status_code, 200)
        at_risk.refresh_from_db()
        self.run_check(now + timedelta(minutes=1))
        at_risk.refresh_from_db()
        breach = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_BREACHED
        )

        response = self.client.get(reverse("sla-escalation-queue"))
        event_ids = {row["id"] for row in response.data["results"]}
        self.assertIn(at_risk.pk, event_ids)
        self.assertIn(breach.pk, event_ids)
        self.assertIsNotNone(at_risk.acknowledged_at)
        self.assertIsNone(breach.acknowledged_at)

    def test_reopening_incident_creates_new_episode_event_and_keeps_history(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=10,
            is_active=True,
        )
        incident = self.make_incident(
            status="RESOLVED",
            resolved_at=now - timedelta(minutes=5),
            sla_due_at=now - timedelta(minutes=10),
        )
        previous_event = self.make_event(
            incident,
            IncidentSlaEscalation.EVENT_BREACHED,
        )
        self.client.force_authenticate(self.officer)

        response = self.client.patch(
            reverse("ticket-status-update", args=[incident.ticket_number]),
            {"status": "IN_PROGRESS"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.sla_escalation_episode, 2)
        self.assertIsNone(incident.resolved_at)
        self.assertTrue(
            IncidentSlaEscalation.objects.filter(pk=previous_event.pk).exists()
        )

        self.run_check(incident.sla_due_at + timedelta(minutes=1))
        new_event = incident.sla_escalations.get(episode=2)
        self.assertEqual(
            new_event.event_type,
            IncidentSlaEscalation.EVENT_BREACHED,
        )
        self.assertEqual(incident.sla_escalations.count(), 2)

    def test_out_of_scope_acknowledgement_is_not_found(self):
        incident = self.make_incident(campus=self.other_campus)
        event = self.make_event(
            incident,
            IncidentSlaEscalation.EVENT_BREACHED,
        )

        response = self.client.post(
            reverse("sla-escalation-acknowledge", args=[event.pk])
        )

        self.assertEqual(response.status_code, 404)
        event.refresh_from_db()
        self.assertIsNone(event.acknowledged_at)
        self.assertFalse(
            TicketAuditEntry.objects.filter(
                incident=incident,
                action=TicketAuditEntry.ACTION_SLA_ESCALATION_ACKNOWLEDGED,
            ).exists()
        )

    def test_acknowledgement_requires_supervisor_permission(self):
        incident = self.make_incident(sla_due_at=timezone.now())
        event = self.make_event(
            incident,
            IncidentSlaEscalation.EVENT_BREACHED,
        )
        endpoint = reverse("sla-escalation-acknowledge", args=[event.pk])
        self.client.force_authenticate(self.officer)

        response = self.client.post(endpoint)

        self.assertEqual(response.status_code, 403)
        event.refresh_from_db()
        self.assertIsNone(event.acknowledged_at)
