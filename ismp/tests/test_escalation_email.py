from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from ismp.escalation_email import send_escalation_email
from ismp.models import (
    Campus,
    Category,
    Department,
    EscalationEmailLog,
    Incident,
    IncidentSlaEscalation,
    Subcategory,
    UserProfile,
)

User = get_user_model()


def make_user(username, role, email="", department=None, **extra):
    user = User.objects.create_user(
        username, email=email, password="test-password", **extra
    )
    UserProfile.objects.create(user=user, role=role, department=department)
    return user


class EscalationEmailTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.category = Category.objects.create(
            department=cls.department, name="Electrical"
        )
        cls.subcategory = Subcategory.objects.create(
            category=cls.category, name="Lighting", priority="P1", sla="2 hours"
        )
        cls.incident = Incident.objects.create(
            department=cls.department,
            category=cls.category,
            subcategory=cls.subcategory,
            campus=cls.campus,
            title="Power outage in Block A",
            location="Block A",
            description="SECRET DESCRIPTION",
            priority="P1",
            sla="2 hours",
            status="OPEN",
            ticket_number="INC-EMAIL-1",
            sla_due_at=timezone.now(),
        )
        cls.supervisor = make_user(
            "mail.supervisor",
            "Department Supervisor",
            email="supervisor@example.com",
            department=cls.department,
        )

    def make_event(self, event_type="TIER2_ELAPSED", **extra):
        return IncidentSlaEscalation.objects.create(
            incident=self.incident,
            episode=self.incident.sla_escalation_episode,
            event_type=event_type,
            **extra,
        )

    def test_sends_styled_email_with_ticket_details(self):
        event = self.make_event()

        sent = send_escalation_email(self.supervisor, event)

        self.assertTrue(sent)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["supervisor@example.com"])
        self.assertEqual(
            message.subject, "[P1 · Critical] Escalated to Tier 2: INC-EMAIL-1"
        )
        self.assertIn("Power outage in Block A", message.body)
        self.assertIn("Kibuli", message.body)
        self.assertIn("still unresolved", message.body)
        html = message.alternatives[0][0]
        self.assertIn("Ticket escalated", html)
        self.assertIn("INC-EMAIL-1", html)

    def test_report_description_is_never_included(self):
        event = self.make_event()

        send_escalation_email(self.supervisor, event)

        message = mail.outbox[0]
        self.assertNotIn("SECRET DESCRIPTION", message.body)
        self.assertNotIn("SECRET DESCRIPTION", message.alternatives[0][0])

    def test_unpicked_and_overdue_reasons(self):
        unpicked = self.make_event("UNPICKED")
        overdue = self.make_event("TIER3_OVERDUE")

        send_escalation_email(self.supervisor, unpicked)
        send_escalation_email(self.supervisor, overdue)

        self.assertIn("Nobody has picked", mail.outbox[0].body)
        self.assertIn("past its SLA deadline", mail.outbox[1].body)

    def test_manual_escalation_names_who_and_why_and_escapes_html(self):
        officer = make_user(
            "mail.officer", "Campus Action Officer", department=self.department
        )
        event = self.make_event(
            "MANUAL_TIER2",
            reason="<script>alert(1)</script> needs help",
            escalated_by=officer,
        )

        send_escalation_email(self.supervisor, event)

        message = mail.outbox[0]
        self.assertIn("mail.officer escalated this ticket", message.body)
        html = message.alternatives[0][0]
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_same_recipient_is_never_emailed_twice_for_one_event(self):
        event = self.make_event()

        first = send_escalation_email(self.supervisor, event)
        second = send_escalation_email(self.supervisor, event)

        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(len(mail.outbox), 1)

    def test_failed_send_is_retried_and_never_raises(self):
        event = self.make_event()

        with patch(
            "ismp.escalation_email.EmailMultiAlternatives.send",
            side_effect=OSError("smtp down"),
        ):
            failed = send_escalation_email(self.supervisor, event)

        self.assertFalse(failed)
        self.assertFalse(
            EscalationEmailLog.objects.get(
                escalation=event, user=self.supervisor
            ).sent
        )

        retried = send_escalation_email(self.supervisor, event)

        self.assertTrue(retried)
        self.assertEqual(len(mail.outbox), 1)

    def test_users_without_email_or_inactive_are_skipped(self):
        event = self.make_event()
        no_email = make_user(
            "mail.noemail", "Department Supervisor", email=""
        )
        inactive = make_user(
            "mail.inactive",
            "Department Supervisor",
            email="gone@example.com",
            is_active=False,
        )

        self.assertFalse(send_escalation_email(no_email, event))
        self.assertFalse(send_escalation_email(inactive, event))
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(ISMP_ESCALATION_EMAILS=False)
    def test_can_be_switched_off(self):
        event = self.make_event()

        self.assertFalse(send_escalation_email(self.supervisor, event))
        self.assertEqual(len(mail.outbox), 0)