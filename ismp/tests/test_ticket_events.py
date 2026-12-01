"""Every action on a ticket tells the people it concerns: in the app, by email,
and in the ticket's internal notes."""

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Notification,
    ServiceRequest,
    Subcategory,
    TicketFeedback,
    UserProfile,
    WorkNote,
)

pytestmark = pytest.mark.django_db
User = get_user_model()
APP = "https://app.example.test"


@pytest.fixture(autouse=True)
def inline_mail(monkeypatch, settings, django_capture_on_commit_callbacks):
    monkeypatch.setattr("ismp.requester_email._dispatch", lambda job, *a: job(*a))
    monkeypatch.setattr("ismp.status_email._dispatch", lambda *a: None)
    settings.ISMP_PUBLIC_URL = APP
    settings.ISMP_STATUS_EMAILS = True


@pytest.fixture
def commit(django_capture_on_commit_callbacks):
    return lambda: django_capture_on_commit_callbacks(execute=True)


def person(name, role, campus=None, department=None, email=True):
    user = User.objects.create_user(
        name, email=f"{name}@example.com" if email else "", password="x"
    )
    UserProfile.objects.update_or_create(
        user=user,
        defaults={"role": role, "campus": campus, "department": department, "full_name": name.title()},
    )
    return user


@pytest.fixture
def world():
    department = Department.objects.create(name="ICT")
    campus = Campus.objects.create(name="Kibuli")
    category = Category.objects.create(department=department, name="Net")
    sub = Subcategory.objects.create(category=category, name="Wi-Fi", priority="P3", sla="24 hours")

    class W:
        pass

    w = W()
    w.department, w.campus, w.category, w.sub = department, campus, category, sub
    w.requester = person("requester", "Staff", campus, department)
    w.officer = person("officer", "Campus Action Officer", campus, department)
    w.other_officer = person("other.officer", "Campus Action Officer", campus, department)
    w.supervisor = person("supervisor", "Department Supervisor", campus, department)
    w.admin = person("admin", "Administrator")
    return w


def make_incident(w, **extra):
    data = dict(
        requester=w.requester, category=w.category, subcategory=w.sub, campus=w.campus,
        department=w.department, title="Wi-Fi down", location="Lab", description="x",
        priority="P3", sla="24 hours", ticket_number="INC-1", status="IN_PROGRESS",
    )
    data.update(extra)
    return Incident.objects.create(**data)


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def emails_to(address):
    return [m for m in mail.outbox if address in m.to]


def notes(incident):
    return list(WorkNote.objects.filter(incident=incident).order_by("id"))


# ---- reassigning ----------------------------------------------------------


def test_reassigning_tells_the_new_assignee_the_old_one_and_the_requester(world, commit):
    incident = make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())

    with commit():
        response = client_for(world.supervisor).post(
            reverse("ticket-reassign", args=["INC-1"]),
            {"technician_id": world.other_officer.pk, "reason": "Balancing work"},
            format="json",
        )
    assert response.status_code == 200

    # new assignee: email (their in-app notice comes from the reassign itself)
    assert emails_to("other.officer@example.com")
    assert "assigned to you" in emails_to("other.officer@example.com")[0].subject
    assert Notification.objects.filter(user=world.other_officer).count() == 1  # not doubled
    # previous assignee: email
    assert "reassigned" in emails_to("officer@example.com")[0].subject
    # requester: in-app and email
    assert Notification.objects.filter(user=world.requester, title__contains="is now handled by").exists()
    assert "now handled by" in emails_to("requester@example.com")[0].subject
    # nobody tells the supervisor what they just did
    assert not emails_to("supervisor@example.com")


def test_the_internal_notes_say_who_was_told_and_how(world, commit):
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())
    with commit():
        client_for(world.supervisor).post(
            reverse("ticket-reassign", args=["INC-1"]),
            {"technician_id": world.other_officer.pk, "reason": "Balancing work"},
            format="json",
        )

    body = notes(Incident.objects.get(ticket_number="INC-1"))[-1].body
    assert "Other.Officer (new assignee) by email and in the app" in body
    assert "Requester (requester) by email and in the app" in body


def test_an_officer_link_in_the_email_opens_the_officer_page(world, commit):
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())
    with commit():
        client_for(world.supervisor).post(
            reverse("ticket-reassign", args=["INC-1"]),
            {"technician_id": world.other_officer.pk, "reason": "r"},
            format="json",
        )
    assert f"{APP}/officer/tickets/INC-1" in emails_to("other.officer@example.com")[0].alternatives[0][0]
    assert f"{APP}/requests/INC-1" in emails_to("requester@example.com")[0].alternatives[0][0]


# ---- status ---------------------------------------------------------------


def test_a_supervisor_resolving_tells_the_assignee_and_lists_the_requester(world, commit):
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())

    with commit():
        response = client_for(world.supervisor).patch(
            reverse("ticket-status-update", args=["INC-1"]),
            {"status": "RESOLVED", "resolution_summary": "Fixed."},
            format="json",
        )
    assert response.status_code == 200

    assert Notification.objects.filter(user=world.officer, title__contains="is now Resolved").exists()
    assert "is now Resolved" in emails_to("officer@example.com")[0].subject
    # the requester's own email still comes from the existing status email
    assert emails_to("requester@example.com")
    body = notes(Incident.objects.get(ticket_number="INC-1"))[-1].body
    assert "Officer (assignee)" in body and "Requester (requester)" in body


def test_an_officer_changing_their_own_ticket_does_not_notify_themselves(world, commit):
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())
    with commit():
        client_for(world.officer).patch(
            reverse("ticket-status-update", args=["INC-1"]),
            {"status": "RESOLVED", "resolution_summary": "Fixed."},
            format="json",
        )
    assert not Notification.objects.filter(user=world.officer, title__contains="is now Resolved").exists()
    assert not emails_to("officer@example.com")


# ---- priority --------------------------------------------------------------


def test_changing_priority_tells_the_assignee_and_the_requester_without_the_reason(world, commit):
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())
    with commit():
        response = client_for(world.supervisor).patch(
            reverse("ticket-priority-update", args=["INC-1"]),
            {"value": "P1", "reason": "Exams start tomorrow"},
            format="json",
        )
    assert response.status_code == 200

    assert "Critical" in emails_to("officer@example.com")[0].subject
    assert "Exams start tomorrow" in emails_to("officer@example.com")[0].body
    # the reason is internal, so the requester does not get it
    requester_mail = emails_to("requester@example.com")[0]
    assert "Exams start tomorrow" not in requester_mail.body
    assert "Exams start tomorrow" not in requester_mail.alternatives[0][0]
    assert Notification.objects.filter(user=world.requester, title__contains="priority").exists()


# ---- preferences and missing addresses --------------------------------------


def test_someone_who_turned_updates_off_gets_the_app_notice_but_no_email(world, commit):
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())
    UserProfile.objects.filter(user=world.requester).update(notify_ticket_updates=False)
    with commit():
        client_for(world.supervisor).patch(
            reverse("ticket-priority-update", args=["INC-1"]),
            {"value": "P1", "reason": "r"},
            format="json",
        )
    assert Notification.objects.filter(user=world.requester, title__contains="priority").exists()
    assert not emails_to("requester@example.com")
    body = notes(Incident.objects.get(ticket_number="INC-1"))[-1].body
    assert "Requester (requester) in the app" in body


def test_a_person_with_no_email_address_still_gets_the_app_notice(world, commit):
    world.officer.email = ""
    world.officer.save()
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())
    with commit():
        client_for(world.supervisor).patch(
            reverse("ticket-priority-update", args=["INC-1"]),
            {"value": "P1", "reason": "r"},
            format="json",
        )
    assert Notification.objects.filter(user=world.officer, title__contains="Priority of").exists()


def test_internal_notes_are_never_shown_to_a_requester(world, commit):
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())
    with commit():
        client_for(world.supervisor).patch(
            reverse("ticket-priority-update", args=["INC-1"]),
            {"value": "P1", "reason": "r"},
            format="json",
        )
    response = client_for(world.requester).get(reverse("technician-ticket-notes", args=["INC-1"]))
    assert response.status_code in (403, 404)
    staff = client_for(world.supervisor).get(reverse("technician-ticket-notes", args=["INC-1"]))
    assert staff.status_code == 200
    assert any(row["author_name"] == "System" for row in staff.data)


# ---- notes, reopening, rating ----------------------------------------------


def test_a_new_internal_note_tells_the_assignee_but_not_the_author(world, commit):
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())
    with commit():
        response = client_for(world.supervisor).post(
            reverse("technician-ticket-notes", args=["INC-1"]),
            {"body": "Please check the cable first."},
            format="json",
        )
    assert response.status_code == 201
    assert Notification.objects.filter(user=world.officer, title__contains="internal note").exists()
    assert "Please check the cable" in emails_to("officer@example.com")[0].body
    assert not emails_to("supervisor@example.com")
    # a note about a note would only clutter the notes
    assert WorkNote.objects.filter(incident__ticket_number="INC-1").count() == 1


def test_reopening_emails_the_assignee_and_notes_it(world, commit):
    make_incident(
        world, status="RESOLVED", resolved_at=timezone.now(),
        assigned_to=world.officer, accepted_at=timezone.now(),
    )
    with commit():
        response = client_for(world.requester).post(
            reverse("ticket-reopen", args=["INC-1"]),
            {"reason": "It is broken again."},
            format="json",
        )
    assert response.status_code == 200
    assert "reopened" in emails_to("officer@example.com")[0].subject
    assert "It is broken again" in emails_to("officer@example.com")[0].body
    assert any("reopened" in n.body for n in notes(Incident.objects.get(ticket_number="INC-1")))


def test_a_rating_tells_the_person_who_handled_the_ticket(world, commit):
    make_incident(world, status="RESOLVED", assigned_to=world.officer, accepted_at=timezone.now())
    with commit():
        response = client_for(world.requester).post(
            reverse("ticket-feedback", args=["INC-1"]),
            {"rating": 5, "comment": "Quick and kind"},
            format="json",
        )
    assert response.status_code == 201
    assert TicketFeedback.objects.count() == 1
    assert Notification.objects.filter(user=world.officer, title__contains="rated 5/5").exists()
    assert "Quick and kind" in emails_to("officer@example.com")[0].body


# ---- service requests ------------------------------------------------------


def test_service_requests_are_announced_too(world, commit):
    ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE", ticketNumber="REQ-1", category="IT", title="Laptop",
        description="x", reportedBy="b", status="IN_PROGRESS", requester=world.requester,
        campus=world.campus, department=world.department,
        assigned_to=world.officer, accepted_at=timezone.now(),
    )
    with commit():
        response = client_for(world.supervisor).patch(
            reverse("ticket-priority-update", args=["REQ-1"]),
            {"value": "HIGH", "reason": "Needed now"},
            format="json",
        )
    assert response.status_code == 200
    assert Notification.objects.filter(user=world.officer, ticket_number="REQ-1").exists()
    assert WorkNote.objects.filter(service_request=ticket).exists()


# ---- it must never break the action ----------------------------------------


def test_a_failure_while_telling_people_never_stops_the_action(world, commit, monkeypatch):
    make_incident(world, assigned_to=world.officer, accepted_at=timezone.now())

    def boom(*args, **kwargs):
        raise RuntimeError("mail trouble")

    monkeypatch.setattr("ismp.ticket_events._write_note", boom)
    with commit():
        response = client_for(world.supervisor).patch(
            reverse("ticket-priority-update", args=["INC-1"]),
            {"value": "P1", "reason": "r"},
            format="json",
        )
    assert response.status_code == 200
    assert Incident.objects.get(ticket_number="INC-1").priority == "P1"
    # the notice written before the failure was rolled back with it
    assert not Notification.objects.filter(user=world.officer, title__contains="Priority of").exists()


# ---- escalation unchanged ---------------------------------------------------


def test_incident_escalations_are_untouched(world):
    incident = make_incident(world)
    IncidentSlaEscalation.objects.create(
        incident=incident, episode=incident.sla_escalation_episode,
        event_type=IncidentSlaEscalation.EVENT_BREACHED, tier=2,
    )
    assert not WorkNote.objects.exists()
