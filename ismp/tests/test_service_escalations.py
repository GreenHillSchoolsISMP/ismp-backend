from datetime import datetime, time, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from ismp.campus_queue import ROLE_OFFICER, ROLE_SUPERVISOR
from ismp.models import (
    Campus,
    Department,
    Notification,
    ServiceRequest,
    ServiceRequestEscalation,
    UserProfile,
)
from ismp.service_escalations import check_service_escalations
from ismp.sla_calendar import WorkingCalendar

User = get_user_model()
TZ = ZoneInfo("Africa/Kampala")

# The clock always runs, so only the 24-hour wait matters.
ALWAYS = WorkingCalendar(
    tz=TZ, week={day: ((time(0, 0), time(23, 59)),) for day in range(7)}
)
# Monday to Friday, 08:00 to 17:00.
OFFICE = WorkingCalendar(
    tz=TZ, week={day: ((time(8, 0), time(17, 0)),) for day in range(5)}
)

MONDAY_10AM = datetime(2026, 12, 7, 10, 0, tzinfo=TZ)
FRIDAY_5_30PM = datetime(2026, 12, 11, 17, 30, tzinfo=TZ)
NEXT_MONDAY_8AM = datetime(2026, 12, 14, 8, 0, tzinfo=TZ)


def make_user(username, role, campus=None, department=None, email=""):
    user = User.objects.create_user(username, password="pass12345", email=email)
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class ServiceEscalationTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.other_campus = Campus.objects.create(name="Buwaate")
        cls.empty_campus = Campus.objects.create(name="International")
        cls.requester = make_user("requester", "Staff")
        cls.supervisor = make_user(
            "supervisor", ROLE_SUPERVISOR, cls.campus, cls.department,
            email="supervisor@example.com",
        )
        cls.other_supervisor = make_user(
            "other.supervisor", ROLE_SUPERVISOR, cls.other_campus, cls.department
        )
        cls.officer = make_user("officer", ROLE_OFFICER, cls.campus, cls.department)

    # --- helpers -----------------------------------------------------------

    def make_service(self, unpicked_since=MONDAY_10AM, **overrides):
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
        request = ServiceRequest.objects.create(**fields)
        if unpicked_since is not None:
            ServiceRequest.objects.filter(pk=request.pk).update(
                unpicked_since=unpicked_since
            )
            request.refresh_from_db()
        return request

    def run_check(self, now, calendar=ALWAYS):
        with mock.patch(
            "ismp.service_escalations.load_calendar", return_value=calendar
        ):
            return check_service_escalations(now=now)

    def notified_users(self, request):
        return set(
            Notification.objects.filter(
                service_escalation__service_request=request
            ).values_list("user__username", flat=True)
        )

    # --- the clock ---------------------------------------------------------

    def test_a_new_service_request_starts_its_unpicked_clock(self):
        request = self.make_service(unpicked_since=None)
        self.assertIsNotNone(request.unpicked_since)

    def test_a_legacy_incident_ticket_has_no_unpicked_clock(self):
        request = self.make_service(unpicked_since=None, ticket_type="INCIDENT")
        self.assertIsNone(request.unpicked_since)

    # --- when it escalates -------------------------------------------------

    def test_nothing_happens_before_24_hours(self):
        request = self.make_service()
        counts = self.run_check(MONDAY_10AM + timedelta(hours=23, minutes=59))
        self.assertEqual(counts["created"], 0)
        self.assertFalse(request.escalations.exists())

    def test_escalates_after_24_hours_to_the_campus_supervisor_only(self):
        request = self.make_service()
        counts = self.run_check(MONDAY_10AM + timedelta(hours=24))
        self.assertEqual(counts["created"], 1)
        self.assertEqual(counts["notified"], 1)
        self.assertEqual(self.notified_users(request), {"supervisor"})
        escalation = request.escalations.get()
        self.assertIsNotNone(escalation.notifications_sent_at)

    def test_escalates_only_once_per_unpicked_spell(self):
        request = self.make_service()
        self.run_check(MONDAY_10AM + timedelta(hours=24))
        self.run_check(MONDAY_10AM + timedelta(hours=25))
        self.assertEqual(request.escalations.count(), 1)
        self.assertEqual(
            Notification.objects.filter(
                service_escalation__service_request=request
            ).count(),
            1,
        )

    def test_a_new_unpicked_spell_can_escalate_again(self):
        request = self.make_service()
        self.run_check(MONDAY_10AM + timedelta(hours=24))
        ServiceRequest.objects.filter(pk=request.pk).update(
            unpicked_episode=request.unpicked_episode + 1,
            unpicked_since=MONDAY_10AM + timedelta(hours=30),
        )
        self.run_check(MONDAY_10AM + timedelta(hours=54))
        self.assertEqual(request.escalations.count(), 2)

    def test_due_outside_working_hours_waits_for_the_next_opening(self):
        # Raised Friday 17:30, so 24 hours ends Saturday 17:30.
        request = self.make_service(unpicked_since=FRIDAY_5_30PM)
        saturday_evening = FRIDAY_5_30PM + timedelta(hours=24, minutes=30)
        self.assertEqual(self.run_check(saturday_evening, OFFICE)["created"], 0)
        just_before = NEXT_MONDAY_8AM - timedelta(minutes=1)
        self.assertEqual(self.run_check(just_before, OFFICE)["created"], 0)
        self.assertEqual(self.run_check(NEXT_MONDAY_8AM, OFFICE)["created"], 1)
        self.assertTrue(request.escalations.exists())

    # --- what stops it -----------------------------------------------------

    def test_an_accepted_request_does_not_escalate(self):
        request = self.make_service()
        ServiceRequest.objects.filter(pk=request.pk).update(
            assigned_to=self.officer, accepted_at=MONDAY_10AM
        )
        self.assertEqual(
            self.run_check(MONDAY_10AM + timedelta(hours=48))["created"], 0
        )

    def test_assigned_but_not_accepted_still_escalates(self):
        request = self.make_service()
        ServiceRequest.objects.filter(pk=request.pk).update(
            assigned_to=self.officer, accepted_at=None
        )
        self.assertEqual(
            self.run_check(MONDAY_10AM + timedelta(hours=24))["created"], 1
        )

    def test_a_resolved_request_does_not_escalate(self):
        self.make_service(status="RESOLVED")
        self.assertEqual(
            self.run_check(MONDAY_10AM + timedelta(hours=48))["created"], 0
        )

    def test_claiming_a_request_stops_its_clock(self):
        request = self.make_service()
        self.client.force_authenticate(self.officer)
        self.client.post(reverse("ticket-self-assign", args=[request.ticketNumber]))
        request.refresh_from_db()
        self.assertEqual(request.assigned_to_id, self.officer.pk)
        self.assertIsNone(request.unpicked_since)
        self.assertEqual(
            self.run_check(MONDAY_10AM + timedelta(hours=48))["created"], 0
        )

    # --- who is told -------------------------------------------------------

    def test_without_a_supervisor_the_escalation_stays_pending(self):
        request = self.make_service(campus=self.empty_campus)
        counts = self.run_check(MONDAY_10AM + timedelta(hours=24))
        self.assertEqual(counts["created"], 1)
        self.assertEqual(counts["notified"], 0)
        self.assertEqual(counts["errors"], 1)
        self.assertIsNone(request.escalations.get().notifications_sent_at)

    @override_settings(ISMP_ESCALATION_EMAILS=True)
    def test_the_supervisor_is_emailed(self):
        request = self.make_service()
        self.run_check(MONDAY_10AM + timedelta(hours=24))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["supervisor@example.com"])
        self.assertIn(request.ticketNumber, mail.outbox[0].subject)


class ServiceEscalationQueueTests(ServiceEscalationTests):
    """The supervisor queue and acknowledge endpoints."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from ismp.campus_queue import ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD

        cls.admin = make_user("admin", ROLE_ADMINISTRATOR)
        cls.head = make_user("head", ROLE_DEPARTMENT_HEAD, None, cls.department)

    def escalate(self):
        request = self.make_service()
        self.run_check(MONDAY_10AM + timedelta(hours=24))
        return request.escalations.get()

    def queue(self, user):
        self.client.force_authenticate(user)
        return self.client.get(reverse("service-escalation-list"))

    def acknowledge(self, user, escalation):
        self.client.force_authenticate(user)
        return self.client.post(
            reverse("service-escalation-acknowledge", args=[escalation.pk])
        )

    def test_the_campus_supervisor_sees_it(self):
        escalation = self.escalate()
        response = self.queue(self.supervisor)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.json()["results"]], [escalation.pk])

    def test_another_campus_supervisor_does_not(self):
        self.escalate()
        self.assertEqual(self.queue(self.other_supervisor).json()["results"], [])

    def test_an_administrator_sees_it_and_a_head_does_not(self):
        self.escalate()
        self.assertEqual(len(self.queue(self.admin).json()["results"]), 1)
        self.assertEqual(self.queue(self.head).json()["results"], [])

    def test_an_officer_is_refused(self):
        self.assertEqual(self.queue(self.officer).status_code, 403)

    def test_acknowledge_once(self):
        escalation = self.escalate()
        first = self.acknowledge(self.supervisor, escalation)
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()["acknowledged"])
        self.assertEqual(self.acknowledge(self.supervisor, escalation).status_code, 409)

    def test_acknowledge_outside_scope_is_404(self):
        escalation = self.escalate()
        self.assertEqual(self.acknowledge(self.other_supervisor, escalation).status_code, 404)

    def test_picking_it_up_removes_it_from_the_queue(self):
        self.escalate()
        request = ServiceRequest.objects.get()
        self.client.force_authenticate(self.officer)
        self.client.post(reverse("ticket-self-assign", args=[request.ticketNumber]))
        self.assertEqual(self.queue(self.supervisor).json()["results"], [])


class ServiceRequestAdminClockTests(APITestCase):
    """Edits in the Django admin keep the unpicked clock right."""

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.requester = make_user("requester", "Staff")
        cls.officer = make_user("officer", ROLE_OFFICER, cls.campus, cls.department)

    def setUp(self):
        from django.contrib import admin as django_admin

        from ismp.admin import ServiceRequestAdmin

        self.ticket = ServiceRequest.objects.create(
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
        self.model_admin = ServiceRequestAdmin(ServiceRequest, django_admin.site)

    def save(self, **changes):
        obj = ServiceRequest.objects.get(pk=self.ticket.pk)
        for field, value in changes.items():
            setattr(obj, field, value)
        self.model_admin.save_model(None, obj, None, True)
        obj.refresh_from_db()
        return obj

    def test_assigning_starts_a_new_spell(self):
        before = self.ticket.unpicked_episode
        obj = self.save(assigned_to=self.officer)
        self.assertIsNotNone(obj.unpicked_since)
        self.assertIsNone(obj.accepted_at)
        self.assertEqual(obj.unpicked_episode, before + 1)

    def test_accepting_stops_the_clock(self):
        from django.utils import timezone

        self.save(assigned_to=self.officer)
        obj = self.save(accepted_at=timezone.now())
        self.assertIsNone(obj.unpicked_since)

    def test_resolving_stops_the_clock(self):
        obj = self.save(status="RESOLVED")
        self.assertIsNone(obj.unpicked_since)

    def test_reopening_an_unpicked_request_restarts_the_clock(self):
        self.save(status="RESOLVED")
        obj = self.save(status="REOPENED")
        self.assertIsNotNone(obj.unpicked_since)
