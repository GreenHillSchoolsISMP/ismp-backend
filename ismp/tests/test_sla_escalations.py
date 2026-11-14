from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.test import TestCase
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
    SuggestedResolver,
    TicketAuditEntry,
    UserProfile,
)
from ismp.sla_thresholds import (
    DEFAULT_AT_RISK_WINDOW,
    at_risk_window,
    at_risk_windows,
    remaining_time,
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

    def test_new_unassigned_incident_starts_a_reliable_unpicked_timer(self):
        created_at_before = timezone.now()
        incident = self.make_incident()

        self.assertIsNotNone(incident.unpicked_since)
        self.assertGreaterEqual(incident.unpicked_since, created_at_before)
        self.assertLessEqual(incident.unpicked_since, timezone.now())
        self.assertEqual(incident.unpicked_episode, 1)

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

    def test_tier2_waits_from_breach_and_tier3_waits_from_tier2(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=60,
            tier2_wait_minutes=10,
            tier3_wait_minutes=20,
        )
        administrator = make_user("sla.admin", "Administrator")
        incident = self.make_incident(
            sla_due_at=now - timedelta(hours=1)
        )

        self.run_check(now)
        breach = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_BREACHED
        )
        IncidentSlaEscalation.objects.filter(pk=breach.pk).update(
            created_at=now - timedelta(minutes=11)
        )
        Incident.objects.filter(pk=incident.pk).update(
            sla_breach_at=now - timedelta(minutes=11)
        )
        self.run_check(now)

        tier2 = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_TIER2_OVERDUE
        )
        self.assertEqual(tier2.tier, 2)
        self.assertSetEqual(
            set(
                Notification.objects.filter(sla_escalation=tier2)
                .values_list("user_id", flat=True)
            ),
            {self.supervisor.pk, self.other_supervisor.pk},
        )

        before_tier3 = tier2.created_at + timedelta(minutes=19)
        self.run_check(before_tier3)
        self.assertFalse(
            incident.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_TIER3_OVERDUE
            ).exists()
        )

        due_tier3 = tier2.created_at + timedelta(minutes=20)
        self.run_check(due_tier3)
        tier3 = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_TIER3_OVERDUE
        )
        self.assertEqual(tier3.tier, 3)
        self.assertSetEqual(
            set(
                Notification.objects.filter(sla_escalation=tier3)
                .values_list("user_id", flat=True)
            ),
            {administrator.pk},
        )

    def make_elapsed_target(self, **extra):
        return SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=1440,
            tier2_elapsed_minutes=30,
            tier3_elapsed_minutes=60,
            **extra,
        )

    def make_elapsed_incident(self, started_minutes_ago, now, **overrides):
        # Due far in the future, so only the matrix times can fire.
        incident = self.make_incident(
            sla_due_at=now + timedelta(days=2), **overrides
        )
        Incident.objects.filter(pk=incident.pk).update(
            sla_clock_started_at=now - timedelta(minutes=started_minutes_ago),
            sla_paused_seconds=0,
        )
        incident.refresh_from_db()
        return incident

    def test_matrix_tier2_fires_at_its_elapsed_time_and_not_before(self):
        now = timezone.now()
        self.make_elapsed_target()
        incident = self.make_elapsed_incident(29, now)

        self.run_check(now)
        self.assertFalse(
            incident.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_TIER2_ELAPSED
            ).exists()
        )

        self.run_check(now + timedelta(minutes=1))
        tier2 = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_TIER2_ELAPSED
        )
        self.assertEqual(tier2.tier, 2)
        self.assertSetEqual(
            set(
                Notification.objects.filter(sla_escalation=tier2)
                .values_list("user_id", flat=True)
            ),
            {self.supervisor.pk, self.other_supervisor.pk},
        )

    def test_automatic_escalation_emails_each_recipient_once(self):
        now = timezone.now()
        self.make_elapsed_target()
        User.objects.filter(pk=self.supervisor.pk).update(
            email="supervisor@example.com"
        )
        User.objects.filter(pk=self.other_supervisor.pk).update(
            email="supervisor2@example.com"
        )
        incident = self.make_elapsed_incident(29, now)
        mail.outbox.clear()

        self.run_check(now + timedelta(minutes=1))

        self.assertEqual(
            sorted(message.to[0] for message in mail.outbox),
            ["supervisor2@example.com", "supervisor@example.com"],
        )
        for message in mail.outbox:
            self.assertIn(incident.ticket_number, message.subject)
            self.assertIn("Tier 2", message.subject)

        # A later evaluator run must not send them again.
        self.run_check(now + timedelta(minutes=2))
        self.assertEqual(len(mail.outbox), 2)

    def test_mail_failure_never_stops_an_escalation(self):
        now = timezone.now()
        self.make_elapsed_target()
        User.objects.filter(pk=self.supervisor.pk).update(
            email="supervisor@example.com"
        )
        incident = self.make_elapsed_incident(29, now)

        with patch(
            "ismp.escalation_email.EmailMultiAlternatives.send",
            side_effect=OSError("smtp down"),
        ):
            self.run_check(now + timedelta(minutes=1))

        tier2 = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_TIER2_ELAPSED
        )
        self.assertIsNotNone(tier2.notifications_sent_at)
        self.assertTrue(
            Notification.objects.filter(
                sla_escalation=tier2, user=self.supervisor
            ).exists()
        )

    def test_matrix_tier3_notifies_department_heads_and_administrators(self):
        now = timezone.now()
        self.make_elapsed_target()
        head = make_user(
            "sla.head", "Department Head", self.campus, self.department
        )
        make_user(
            "sla.head.other",
            "Department Head",
            self.other_campus,
            self.other_department,
        )
        administrator = make_user("sla.admin.elapsed", "Administrator")
        incident = self.make_elapsed_incident(59, now)

        self.run_check(now + timedelta(minutes=1))

        tier3 = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_TIER3_ELAPSED
        )
        self.assertEqual(tier3.tier, 3)
        self.assertSetEqual(
            set(
                Notification.objects.filter(sla_escalation=tier3)
                .values_list("user_id", flat=True)
            ),
            {head.pk, administrator.pk},
        )

    def test_matrix_events_are_created_only_once(self):
        now = timezone.now()
        self.make_elapsed_target()
        incident = self.make_elapsed_incident(40, now)

        self.run_check(now)
        self.run_check(now + timedelta(minutes=5))

        self.assertEqual(
            incident.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_TIER2_ELAPSED
            ).count(),
            1,
        )

    def test_matrix_times_replace_the_after_breach_tiers(self):
        now = timezone.now()
        self.make_elapsed_target(
            tier2_wait_minutes=10, tier3_wait_minutes=20
        )
        incident = self.make_incident(sla_due_at=now - timedelta(hours=1))
        Incident.objects.filter(pk=incident.pk).update(
            sla_clock_started_at=now - timedelta(minutes=5),
            sla_paused_seconds=0,
        )

        self.run_check(now)
        breach = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_BREACHED
        )
        self.run_check(breach.created_at + timedelta(minutes=25))

        self.assertFalse(
            incident.sla_escalations.filter(
                event_type__in=[
                    IncidentSlaEscalation.EVENT_TIER2_OVERDUE,
                    IncidentSlaEscalation.EVENT_TIER3_OVERDUE,
                ]
            ).exists()
        )

    def test_matrix_clock_does_not_count_paused_time(self):
        now = timezone.now()
        self.make_elapsed_target()
        incident = self.make_elapsed_incident(45, now)
        # 30 of those 45 minutes were spent on hold.
        Incident.objects.filter(pk=incident.pk).update(
            sla_paused_seconds=1800
        )

        self.run_check(now)
        self.assertFalse(
            incident.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_TIER2_ELAPSED
            ).exists()
        )

        self.run_check(now + timedelta(minutes=15))
        self.assertTrue(
            incident.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_TIER2_ELAPSED
            ).exists()
        )

    def test_matrix_escalation_waits_while_the_ticket_is_paused(self):
        now = timezone.now()
        self.make_elapsed_target()
        incident = self.make_elapsed_incident(90, now)
        Incident.objects.filter(pk=incident.pk).update(
            sla_paused_at=now - timedelta(minutes=1)
        )

        self.run_check(now)

        self.assertFalse(
            incident.sla_escalations.filter(
                event_type__in=[
                    IncidentSlaEscalation.EVENT_TIER2_ELAPSED,
                    IncidentSlaEscalation.EVENT_TIER3_ELAPSED,
                ]
            ).exists()
        )

    def test_matrix_escalation_stops_once_the_ticket_is_resolved(self):
        now = timezone.now()
        self.make_elapsed_target()
        incident = self.make_elapsed_incident(90, now)
        Incident.objects.filter(pk=incident.pk).update(status="RESOLVED")

        self.run_check(now)

        self.assertFalse(
            incident.sla_escalations.filter(
                event_type__in=[
                    IncidentSlaEscalation.EVENT_TIER2_ELAPSED,
                    IncidentSlaEscalation.EVENT_TIER3_ELAPSED,
                ]
            ).exists()
        )

    def test_reassignment_preserves_breach_anchor_without_duplicate_breach(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=60,
            tier2_wait_minutes=10,
            tier3_wait_minutes=20,
        )
        incident = self.make_incident(
            sla_due_at=now - timedelta(hours=1)
        )
        self.run_check(now)
        breach = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_BREACHED
        )
        self.run_check(breach.created_at + timedelta(minutes=10))
        tier2 = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_TIER2_OVERDUE
        )
        self.assertEqual(tier2.notifications.count(), 2)

        Incident.objects.filter(pk=incident.pk).update(
            sla_escalation_episode=2,
            assigned_to=self.officer,
            accepted_at=None,
            unpicked_since=now,
            unpicked_episode=2,
        )
        incident.refresh_from_db()
        self.assertEqual(incident.sla_due_at, now - timedelta(hours=1))
        self.assertEqual(incident.sla_breach_at, breach.created_at)

        self.run_check(tier2.created_at + timedelta(minutes=1))
        self.assertEqual(
            incident.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_BREACHED
            ).count(),
            1,
        )
        self.assertEqual(
            incident.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_TIER2_OVERDUE
            ).count(),
            1,
        )
        self.assertEqual(tier2.notifications.count(), 2)
        self.assertFalse(
            incident.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_TIER3_OVERDUE
            ).exists()
        )

        self.run_check(tier2.created_at + timedelta(minutes=20))
        tier3 = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_TIER3_OVERDUE
        )
        self.assertEqual(tier3.episode, 2)
        self.assertGreaterEqual(
            tier3.created_at,
            tier2.created_at + timedelta(minutes=20),
        )

    def test_unpicked_escalates_unassigned_and_assigned_unaccepted_once(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=60,
            unpicked_wait_minutes=5,
        )
        unassigned = self.make_incident(
            unpicked_since=now - timedelta(minutes=6)
        )
        assigned_unaccepted = self.make_incident(
            assigned_to=self.officer,
            accepted_at=None,
            unpicked_since=now - timedelta(minutes=6),
        )
        accepted = self.make_incident(
            assigned_to=self.officer,
            accepted_at=now,
            unpicked_since=None,
        )

        self.run_check(now)
        self.run_check(now + timedelta(minutes=1))

        for incident in (unassigned, assigned_unaccepted):
            event = incident.sla_escalations.get(
                event_type=IncidentSlaEscalation.EVENT_UNPICKED
            )
            notifications = Notification.objects.filter(sla_escalation=event)
            self.assertEqual(event.tier, 2)
            self.assertEqual(notifications.count(), 2)
            self.assertSetEqual(
                set(notifications.values_list("user_id", flat=True)),
                {self.supervisor.pk, self.other_supervisor.pk},
            )
        self.assertFalse(
            accepted.sla_escalations.filter(
                event_type=IncidentSlaEscalation.EVENT_UNPICKED
            ).exists()
        )

    def test_superseded_unpicked_episode_does_not_deliver_pending_alert(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=60,
            unpicked_wait_minutes=5,
        )
        incident = self.make_incident(
            unpicked_since=now - timedelta(minutes=6)
        )
        with patch(
            "ismp.management.commands.check_sla_escalations."
            "create_sla_escalation_notification",
            side_effect=RuntimeError("notification database failure"),
        ):
            self.run_check(now)

        event = incident.sla_escalations.get(
            event_type=IncidentSlaEscalation.EVENT_UNPICKED
        )
        self.assertIsNone(event.notifications_sent_at)
        Incident.objects.filter(pk=incident.pk).update(
            assigned_to=self.officer,
            accepted_at=None,
            unpicked_since=now,
            unpicked_episode=2,
        )

        self.run_check(now + timedelta(minutes=1))

        event.refresh_from_db()
        self.assertIsNone(event.notifications_sent_at)
        self.assertFalse(event.notifications.exists())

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
        self.assertIn("Could not notify recipients", errors)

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
            sla_breach_at=stale_event.created_at,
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
            "No active escalation recipient",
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
        self.assertEqual(event_data["reason"], "Breached")
        self.assertEqual(event_data["tier"], 1)
        self.assertEqual(event_data["incident_status"], "OPEN")
        self.assertEqual(event_data["notifications_sent_at"] is not None, True)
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

    # --- Configurable At-Risk windows (DS-04) ---------------------------

    def test_at_risk_window_is_configurable_per_priority(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P1",
            target_minutes=240,
            at_risk_minutes=120,
            is_active=True,
        )
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=60,
            at_risk_minutes=15,
            is_active=True,
        )
        wide_window = self.make_incident(
            priority="P1",
            sla_due_at=now + timedelta(minutes=90),
        )
        narrow_window = self.make_incident(
            priority="P3",
            sla_due_at=now + timedelta(minutes=30),
        )

        self.run_check(now)

        self.assertEqual(
            wide_window.sla_escalations.get().event_type,
            IncidentSlaEscalation.EVENT_AT_RISK,
        )
        self.assertFalse(narrow_window.sla_escalations.exists())

    def test_missing_at_risk_minutes_falls_back_to_sixty_minutes(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=480,
            at_risk_minutes=None,
            is_active=True,
        )
        inside_default = self.make_incident(
            sla_due_at=now + timedelta(minutes=59)
        )
        outside_default = self.make_incident(
            sla_due_at=now + timedelta(minutes=61)
        )

        self.run_check(now)

        self.assertEqual(
            inside_default.sla_escalations.get().event_type,
            IncidentSlaEscalation.EVENT_AT_RISK,
        )
        self.assertFalse(outside_default.sla_escalations.exists())

    def test_at_risk_threshold_boundary_is_inclusive(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=120,
            at_risk_minutes=30,
            is_active=True,
        )
        exactly_on_threshold = self.make_incident(
            sla_due_at=now + timedelta(minutes=30)
        )
        just_outside_threshold = self.make_incident(
            sla_due_at=now + timedelta(minutes=30, seconds=1)
        )

        self.run_check(now)

        self.assertEqual(
            exactly_on_threshold.sla_escalations.get().event_type,
            IncidentSlaEscalation.EVENT_AT_RISK,
        )
        self.assertFalse(just_outside_threshold.sla_escalations.exists())

    def test_configured_at_risk_alert_is_created_once(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=120,
            at_risk_minutes=30,
            is_active=True,
        )
        incident = self.make_incident(
            sla_due_at=now + timedelta(minutes=20)
        )

        self.run_check(now)
        self.run_check(now + timedelta(minutes=1))
        self.run_check(now + timedelta(minutes=2))

        event = incident.sla_escalations.get()
        self.assertEqual(
            event.event_type,
            IncidentSlaEscalation.EVENT_AT_RISK,
        )
        self.assertEqual(incident.sla_escalations.count(), 1)
        self.assertEqual(
            Notification.objects.filter(sla_escalation=event).count(),
            2,
        )

    def test_priority_change_uses_the_new_priority_window(self):
        now = timezone.now()
        SLATarget.objects.create(
            category=self.category,
            priority="P1",
            target_minutes=120,
            at_risk_minutes=110,
            is_active=True,
        )
        incident = self.make_incident(
            sla_due_at=now + timedelta(minutes=90)
        )
        self.run_check(now)
        self.assertFalse(incident.sla_escalations.exists())

        response = self.client.patch(
            reverse("ticket-priority-update", args=[incident.ticket_number]),
            {"value": "P1", "reason": "Safety critical"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        incident.refresh_from_db()
        self.assertEqual(incident.sla_escalation_episode, 2)
        self.run_check(incident.sla_due_at - timedelta(minutes=100))
        event = incident.sla_escalations.get(episode=2)
        self.assertEqual(
            event.event_type,
            IncidentSlaEscalation.EVENT_AT_RISK,
        )

    # --- Escalation recipients ------------------------------------------

    def test_assigned_resolver_receives_the_at_risk_alert(self):
        now = timezone.now()
        incident = self.make_incident(
            sla_due_at=now + timedelta(minutes=5),
            assigned_to=self.officer,
        )

        self.run_check(now)

        event = incident.sla_escalations.get()
        notified_user_ids = set(
            Notification.objects.filter(
                sla_escalation=event
            ).values_list("user_id", flat=True)
        )
        self.assertSetEqual(
            notified_user_ids,
            {self.supervisor.pk, self.other_supervisor.pk, self.officer.pk},
        )

    def test_suggested_resolvers_receive_the_at_risk_alert(self):
        now = timezone.now()
        suggested = make_user(
            "sla.suggested.resolver",
            "Campus Action Officer",
            self.campus,
            self.department,
        )
        incident = self.make_incident(
            sla_due_at=now + timedelta(minutes=5)
        )
        SuggestedResolver.objects.create(
            incident=incident,
            resolver=suggested,
        )

        self.run_check(now)

        event = incident.sla_escalations.get()
        notified_user_ids = set(
            Notification.objects.filter(
                sla_escalation=event
            ).values_list("user_id", flat=True)
        )
        self.assertSetEqual(
            notified_user_ids,
            {self.supervisor.pk, self.other_supervisor.pk, suggested.pk},
        )

    def test_recipients_are_deduplicated_across_routes(self):
        now = timezone.now()
        incident = self.make_incident(
            sla_due_at=now + timedelta(minutes=5),
            assigned_to=self.supervisor,
        )
        SuggestedResolver.objects.create(
            incident=incident,
            resolver=self.supervisor,
        )

        self.run_check(now)

        event = incident.sla_escalations.get()
        notifications = Notification.objects.filter(sla_escalation=event)
        self.assertEqual(notifications.count(), 2)
        self.assertEqual(
            notifications.filter(user=self.supervisor).count(),
            1,
        )

    def test_inactive_recipients_are_excluded(self):
        now = timezone.now()
        inactive_resolver = make_user(
            "sla.inactive.resolver",
            "Campus Action Officer",
            self.campus,
            self.department,
        )
        inactive_resolver.is_active = False
        inactive_resolver.save(update_fields=["is_active"])
        incident = self.make_incident(
            sla_due_at=now + timedelta(minutes=5),
            assigned_to=inactive_resolver,
        )
        SuggestedResolver.objects.create(
            incident=incident,
            resolver=inactive_resolver,
        )

        self.run_check(now)

        event = incident.sla_escalations.get()
        notified_user_ids = set(
            Notification.objects.filter(
                sla_escalation=event
            ).values_list("user_id", flat=True)
        )
        self.assertSetEqual(
            notified_user_ids,
            {self.supervisor.pk, self.other_supervisor.pk},
        )

    def test_acknowledged_at_risk_event_is_not_notified_later(self):
        now = timezone.now()
        incident = self.make_incident(
            sla_due_at=now + timedelta(minutes=5)
        )
        event = self.make_event(
            incident,
            IncidentSlaEscalation.EVENT_AT_RISK,
        )

        response = self.client.post(
            reverse("sla-escalation-acknowledge", args=[event.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.run_check(now)

        event.refresh_from_db()
        self.assertIsNotNone(event.notifications_sent_at)
        self.assertFalse(event.notifications.exists())
        self.assertEqual(incident.sla_escalations.count(), 1)


class SlaThresholdTests(TestCase):
    """The At-Risk window lookup used by the escalation check."""

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.category = Category.objects.create(
            department=cls.department,
            name="Electrical",
        )

    def test_default_window_is_sixty_minutes(self):
        self.assertEqual(DEFAULT_AT_RISK_WINDOW, timedelta(minutes=60))

    def test_windows_are_keyed_by_category_and_priority(self):
        SLATarget.objects.create(
            category=self.category,
            priority="P1",
            target_minutes=240,
            at_risk_minutes=120,
            is_active=True,
        )
        SLATarget.objects.create(
            category=self.category,
            priority="P2",
            target_minutes=240,
            is_active=True,
        )
        SLATarget.objects.create(
            category=self.category,
            priority="P3",
            target_minutes=240,
            at_risk_minutes=30,
            is_active=False,
        )

        windows = at_risk_windows()

        self.assertEqual(
            windows[(self.category.pk, "P1")],
            timedelta(minutes=120),
        )
        self.assertNotIn((self.category.pk, "P2"), windows)
        self.assertNotIn((self.category.pk, "P3"), windows)

    def test_lookup_falls_back_to_the_default_window(self):
        SLATarget.objects.create(
            category=self.category,
            priority="P1",
            target_minutes=240,
            at_risk_minutes=120,
            is_active=True,
        )
        windows = at_risk_windows()

        self.assertEqual(
            at_risk_window(
                SimpleNamespace(category_id=self.category.pk, priority="P1"),
                windows,
            ),
            timedelta(minutes=120),
        )
        self.assertEqual(
            at_risk_window(
                SimpleNamespace(category_id=self.category.pk, priority="P2"),
                windows,
            ),
            DEFAULT_AT_RISK_WINDOW,
        )
        self.assertEqual(
            at_risk_window(
                SimpleNamespace(category_id=0, priority="P1"),
                windows,
            ),
            DEFAULT_AT_RISK_WINDOW,
        )

    def test_remaining_time_is_derived_from_the_deadline(self):
        now = timezone.now()

        self.assertEqual(
            remaining_time(
                SimpleNamespace(sla_due_at=now + timedelta(minutes=45)),
                now,
            ),
            timedelta(minutes=45),
        )
        self.assertEqual(
            remaining_time(
                SimpleNamespace(sla_due_at=now - timedelta(minutes=5)),
                now,
            ),
            timedelta(minutes=-5),
        )
        self.assertIsNone(
            remaining_time(SimpleNamespace(sla_due_at=None), now)
        )
