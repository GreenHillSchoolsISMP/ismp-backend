from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from ismp.campus_queue import (
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
)
from ismp.models import (
    Campus,
    Department,
    Notification,
    ServiceRequest,
    UserProfile,
)
from ismp.tiers import notify_new_ticket, tier_user_ids

User = get_user_model()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department
    )
    return user


class TierTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(name="Facilities")
        cls.other_department = Department.objects.create(name="ICT")
        cls.campus = Campus.objects.create(name="Kibuli")
        cls.other_campus = Campus.objects.create(name="Buwaate")
        cls.requester = make_user("requester", "Staff")
        cls.officer = make_user("officer", ROLE_OFFICER, cls.campus, cls.department)
        cls.second_officer = make_user(
            "second.officer", ROLE_OFFICER, cls.campus, cls.department
        )
        cls.supervisor = make_user(
            "supervisor", ROLE_SUPERVISOR, cls.campus, cls.department
        )
        cls.head = make_user("head", ROLE_DEPARTMENT_HEAD, None, cls.department)
        cls.other_supervisor = make_user(
            "other.supervisor", ROLE_SUPERVISOR, cls.other_campus, cls.department
        )
        cls.other_head = make_user(
            "other.head", ROLE_DEPARTMENT_HEAD, None, cls.other_department
        )
        cls.other_officer = make_user(
            "other.officer", ROLE_OFFICER, cls.other_campus, cls.department
        )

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

    def claim(self, user, ticket):
        self.client.force_authenticate(user)
        return self.client.post(
            reverse("ticket-self-assign", args=[ticket.ticketNumber])
        )

    def told(self, ticket, title=None):
        found = Notification.objects.filter(ticket_number=ticket.ticketNumber)
        if title is not None:
            found = found.filter(title=title)
        return set(found.values_list("user__username", flat=True))

    # --- who the tiers are ---------------------------------------------------

    def test_the_tiers_are_officers_supervisors_and_the_head(self):
        ids = tier_user_ids(self.make_service())
        self.assertEqual(
            ids,
            {self.officer.pk, self.second_officer.pk, self.supervisor.pk, self.head.pk},
        )

    # --- on submission -------------------------------------------------------

    def test_supervisors_and_the_head_are_told_of_a_new_ticket(self):
        ticket = self.make_service()
        notify_new_ticket("service", ticket)
        self.assertEqual(self.told(ticket), {"supervisor", "head"})

    def test_the_person_who_submitted_is_not_told(self):
        ticket = self.make_service(requester=self.supervisor)
        notify_new_ticket("service", ticket)
        self.assertEqual(self.told(ticket), {"head"})

    def test_the_notice_names_the_officer_it_was_assigned_to(self):
        ticket = self.make_service(assigned_to=self.officer, auto_assigned=True)
        notify_new_ticket("service", ticket)
        notice = Notification.objects.get(
            ticket_number=ticket.ticketNumber, user=self.supervisor
        )
        self.assertIn("has not accepted it yet", notice.message)

    # --- taking a ticket up --------------------------------------------------

    def test_a_department_head_can_take_a_ticket_up(self):
        ticket = self.make_service()
        self.assertEqual(self.claim(self.head, ticket).status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to_id, self.head.pk)
        self.assertIsNotNone(ticket.accepted_at)

    def test_every_tier_is_told_who_took_it_up(self):
        ticket = self.make_service()
        self.assertEqual(self.claim(self.officer, ticket).status_code, 200)
        title = f"Ticket {ticket.ticketNumber} was picked up by officer"
        told = Notification.objects.filter(
            ticket_number=ticket.ticketNumber, title__startswith=f"Ticket {ticket.ticketNumber} was picked up by"
        ).values_list("user__username", flat=True)
        self.assertEqual(set(told), {"second.officer", "supervisor", "head"})
        self.assertNotIn("officer", set(told))
        self.assertTrue(title)

    def test_another_officer_can_take_over_an_auto_tagged_ticket(self):
        ticket = self.make_service(assigned_to=self.officer, auto_assigned=True)
        self.assertEqual(self.claim(self.second_officer, ticket).status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to_id, self.second_officer.pk)
        number = ticket.ticketNumber
        previous = Notification.objects.get(
            user=self.officer, title=f"Ticket {number} was picked up"
        )
        self.assertIn("tagged to you automatically", previous.message)

    def test_a_ticket_assigned_by_hand_cannot_be_taken_over(self):
        # A supervisor's decision is final.
        ticket = self.make_service(assigned_to=self.officer, auto_assigned=False)
        self.assertEqual(self.claim(self.second_officer, ticket).status_code, 409)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to_id, self.officer.pk)

    def test_an_accepted_ticket_cannot_be_taken_over(self):
        ticket = self.make_service(
            assigned_to=self.officer, accepted_at=timezone.now()
        )
        self.assertEqual(self.claim(self.second_officer, ticket).status_code, 409)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to_id, self.officer.pk)

    def test_only_one_person_wins_a_ticket(self):
        ticket = self.make_service()
        self.assertEqual(self.claim(self.officer, ticket).status_code, 200)
        self.assertEqual(self.claim(self.second_officer, ticket).status_code, 409)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_to_id, self.officer.pk)

    def test_people_outside_the_ticket_scope_cannot_take_it(self):
        ticket = self.make_service()
        self.assertEqual(self.claim(self.other_head, ticket).status_code, 404)
        self.assertEqual(self.claim(self.other_supervisor, ticket).status_code, 404)

    def test_a_department_head_can_resolve_a_ticket_they_took_up(self):
        ticket = self.make_service()
        self.assertEqual(self.claim(self.head, ticket).status_code, 200)
        self.client.force_authenticate(self.head)
        response = self.client.patch(
            reverse("ticket-status-update", args=[ticket.ticketNumber]),
            {"status": "RESOLVED", "resolution_summary": "Socket fitted."},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "RESOLVED")

    # --- nobody works their own ticket ---------------------------------------

    def test_you_cannot_take_up_a_ticket_you_raised(self):
        for user in (self.supervisor, self.head, self.officer):
            ticket = self.make_service(requester=user)
            self.assertEqual(self.claim(user, ticket).status_code, 409, user.username)
            ticket.refresh_from_db()
            self.assertIsNone(ticket.assigned_to_id)

    def test_someone_else_can_take_up_a_supervisors_ticket(self):
        ticket = self.make_service(requester=self.supervisor)
        self.assertEqual(self.claim(self.officer, ticket).status_code, 200)

    def test_you_cannot_accept_or_resolve_your_own_ticket(self):
        ticket = self.make_service(
            requester=self.officer, assigned_to=self.officer, auto_assigned=True
        )
        self.client.force_authenticate(self.officer)
        accept = self.client.post(
            reverse("ticket-accept", args=[ticket.ticketNumber])
        )
        self.assertEqual(accept.status_code, 409)
        ServiceRequest.objects.filter(pk=ticket.pk).update(
            accepted_at=timezone.now(), auto_assigned=False
        )
        resolve = self.client.patch(
            reverse("ticket-status-update", args=[ticket.ticketNumber]),
            {"status": "RESOLVED", "resolution_summary": "Done."},
            format="json",
        )
        self.assertEqual(resolve.status_code, 409)

    # --- auto-assignment never picks the person who raised the ticket --------

    def test_auto_assignment_skips_the_requester(self):
        from ismp.auto_assignment import auto_assign

        ticket = self.make_service(requester=self.officer)
        chosen = auto_assign("service", ticket)
        ticket.refresh_from_db()
        self.assertEqual(chosen, self.second_officer)
        self.assertEqual(ticket.assigned_to_id, self.second_officer.pk)

    def test_a_lone_officer_is_not_given_their_own_ticket(self):
        from ismp.auto_assignment import auto_assign

        ticket = self.make_service(
            requester=self.other_officer, campus=self.other_campus
        )
        self.assertIsNone(auto_assign("service", ticket))
        ticket.refresh_from_db()
        self.assertIsNone(ticket.assigned_to_id)
