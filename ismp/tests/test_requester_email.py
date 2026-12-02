import pytest
from django.core import mail
from django.db import transaction
from django.utils import timezone

from ismp.accounts import create_ticket_notification
from ismp.audit import record_status_change
from ismp.models import (
    Campus,
    Category,
    Incident,
    RequesterEmailLog,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

APP = "https://app.example.test"


@pytest.fixture(autouse=True)
def mail_settings(monkeypatch, settings):
    """Send inline instead of in a thread, and fix the settings used."""
    monkeypatch.setattr(
        "ismp.requester_email._dispatch", lambda job, *args: job(*args)
    )
    settings.ISMP_PUBLIC_URL = APP
    settings.ISMP_STATUS_EMAILS = True
    settings.DEFAULT_FROM_EMAIL = (
        "GreenHill ISMP <incident@greenhillacademy.ac.ug>"
    )


@pytest.fixture
def commit(django_capture_on_commit_callbacks):
    """Run a function and then the on-commit callbacks it queued."""

    def _run(fn, *args, **kwargs):
        with django_capture_on_commit_callbacks(execute=True):
            return fn(*args, **kwargs)

    return _run


@pytest.fixture
def requester(django_user_model):
    return django_user_model.objects.create_user(
        username="belinda", email="belinda@example.com", password="x"
    )


@pytest.fixture
def make_incident(db):
    campus = Campus.objects.create(name="Mail Campus", location="Kampala")
    category = Category.objects.create(name="Mail Category")
    subcategory = Subcategory.objects.create(
        category=category, name="Mail Sub", priority="P3", sla="24 hours"
    )
    counter = {"n": 0}

    def _make(**extra):
        counter["n"] += 1
        data = {
            "category": category,
            "subcategory": subcategory,
            "campus": campus,
            "title": "Broken projector",
            "location": "Library",
            "description": "Details",
            "priority": "P3",
            "sla": "24 hours",
            "ticket_number": f"INC-20261118-{counter['n']:04d}",
        }
        data.update(extra)
        return Incident.objects.create(**data)

    return _make


@pytest.fixture
def make_service(db):
    counter = {"n": 0}

    def _make(**extra):
        counter["n"] += 1
        data = {
            "ticket_type": "SERVICE",
            "ticketNumber": f"SRV-20261118-{counter['n']:04d}",
            "category": "Mail Category",
            "title": "New laptop",
            "description": "Details",
            "reportedBy": "Belinda",
            "status": "SUBMITTED",
        }
        data.update(extra)
        return ServiceRequest.objects.create(**data)

    return _make


def move(kind, ticket, old, new, reason="Waiting for the replacement part."):
    ticket.status = new
    ticket.save(update_fields=["status"])
    return record_status_change(
        kind, ticket, None, old, new, timezone.now(), reason
    )


def html_of(message):
    return message.alternatives[0][0]


# ---- confirmation ---------------------------------------------------------


def test_a_signed_in_incident_gets_a_confirmation(
    commit, requester, make_incident
):
    incident = make_incident(requester=requester, source="portal")

    commit(
        create_ticket_notification,
        requester,
        incident.ticket_number,
        incident.title,
        "Mail Category",
    )

    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == ["belinda@example.com"]
    assert incident.ticket_number in message.subject
    assert "report" in message.subject
    assert f"{APP}/requests/{incident.ticket_number}" in html_of(message)
    assert "/track" not in html_of(message)


def test_a_signed_in_service_request_gets_a_confirmation(
    commit, requester, make_service
):
    ticket = make_service(requester=requester)

    commit(
        create_ticket_notification,
        requester,
        ticket.ticketNumber,
        ticket.title,
        "Mail Category",
    )

    assert len(mail.outbox) == 1
    assert "request" in mail.outbox[0].subject
    assert f"{APP}/requests/{ticket.ticketNumber}" in html_of(mail.outbox[0])


def test_the_confirmation_is_never_sent_twice(commit, requester, make_incident):
    incident = make_incident(requester=requester)
    for _ in range(2):
        commit(
            create_ticket_notification,
            requester,
            incident.ticket_number,
            incident.title,
            "Mail Category",
        )
    assert len(mail.outbox) == 1
    assert RequesterEmailLog.objects.filter(
        kind="confirmation", ticket_number=incident.ticket_number
    ).count() == 1


def test_an_account_without_an_email_is_skipped_quietly(
    commit, django_user_model, make_incident
):
    user = django_user_model.objects.create_user(username="noemail")
    incident = make_incident(requester=user)

    notification = commit(
        create_ticket_notification,
        user,
        incident.ticket_number,
        incident.title,
        "Mail Category",
    )

    assert notification is not None  # the in-app notification still exists
    assert mail.outbox == []


# ---- status emails: incidents ---------------------------------------------


@pytest.mark.parametrize(
    "status,label",
    [
        ("IN_PROGRESS", "In progress"),
        ("PENDING", "On hold"),
        ("PENDING_PARTS", "On hold"),
        ("RESOLVED", "Resolved"),
        ("CLOSED", "Closed"),
    ],
)
def test_each_incident_stage_sends_one_email(
    commit, requester, make_incident, status, label
):
    incident = make_incident(requester=requester, status="OPEN")

    commit(move, "incident", incident, "OPEN", status)

    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == f"{incident.ticket_number}: {label}"
    assert mail.outbox[0].to == ["belinda@example.com"]
    assert f"{APP}/requests/{incident.ticket_number}" in html_of(
        mail.outbox[0]
    )


def test_an_incident_moving_to_open_sends_nothing(
    commit, requester, make_incident
):
    incident = make_incident(requester=requester, status="IN_PROGRESS")
    commit(move, "incident", incident, "IN_PROGRESS", "OPEN")
    assert mail.outbox == []


def test_the_hold_reason_is_in_the_email(commit, requester, make_incident):
    incident = make_incident(requester=requester, status="IN_PROGRESS")
    commit(
        move,
        "incident",
        incident,
        "IN_PROGRESS",
        "PENDING_PARTS",
        "Waiting for the replacement part.",
    )
    assert "Waiting for the replacement part." in html_of(mail.outbox[0])


def test_moving_between_two_holds_is_not_a_second_email(
    commit, requester, make_incident
):
    incident = make_incident(requester=requester, status="PENDING")
    commit(move, "incident", incident, "PENDING", "PENDING_PARTS")
    assert mail.outbox == []


# ---- status emails: service requests --------------------------------------


@pytest.mark.parametrize(
    "old,new,label",
    [
        ("PENDING_APPROVAL", "SUBMITTED", "Submitted"),
        ("SUBMITTED", "IN_PROGRESS", "In progress"),
        ("IN_PROGRESS", "PENDING_PARTS", "On hold"),
        ("SUBMITTED", "PENDING_APPROVAL", "Pending approval"),
        ("IN_PROGRESS", "RESOLVED", "Completed"),
        ("RESOLVED", "CLOSED", "Closed"),
    ],
)
def test_each_service_stage_sends_one_email(
    commit, requester, make_service, old, new, label
):
    ticket = make_service(requester=requester, status=old)

    commit(move, "service", ticket, old, new)

    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == f"{ticket.ticketNumber}: {label}"
    assert f"{APP}/requests/{ticket.ticketNumber}" in html_of(mail.outbox[0])


def test_a_completed_service_asks_the_requester_to_confirm_in_service_words(
    commit, requester, make_service
):
    ticket = make_service(
        requester=requester, status="IN_PROGRESS", resolution_summary="Wi-Fi set up and tested."
    )

    commit(move, "service", ticket, "IN_PROGRESS", "RESOLVED", "")

    assert len(mail.outbox) == 1
    page = html_of(mail.outbox[0])
    assert "Your request has been completed." in page
    assert "confirm you received what you asked for" in page
    assert "Confirm your request" in page
    assert "Wi-Fi set up and tested." in page
    assert "not fixed" not in page
    assert "Confirm your resolution" not in page


def test_a_resolved_incident_keeps_its_original_words(commit, requester, make_incident):
    incident = make_incident(requester=requester, status="IN_PROGRESS")

    commit(move, "incident", incident, "IN_PROGRESS", "RESOLVED", "")

    assert mail.outbox[0].subject == f"{incident.ticket_number}: Resolved"
    page = html_of(mail.outbox[0])
    assert "Your report has been resolved." in page
    assert "If it is not fixed" in page
    assert "Confirm your resolution" in page


def test_a_reopened_service_does_not_say_a_problem_was_not_fixed(
    commit, requester, make_service
):
    ticket = make_service(requester=requester, status="RESOLVED")

    commit(move, "service", ticket, "RESOLVED", "REOPENED", "")

    page = html_of(mail.outbox[0])
    assert "something was missing or wrong" in page
    assert "problem is not fixed" not in page


def test_a_reopened_incident_keeps_its_original_words(commit, requester, make_incident):
    incident = make_incident(requester=requester, status="RESOLVED")

    commit(move, "incident", incident, "RESOLVED", "REOPENED", "")

    assert "the problem is not fixed" in html_of(mail.outbox[0])


def test_a_declined_request_says_it_was_declined_and_why(commit, requester, make_service):
    ticket = make_service(
        requester=requester,
        status="SUBMITTED",
        declined_at=timezone.now(),
        decline_reason="The bus is booked for an exam trip that day.",
    )

    commit(move, "service", ticket, "SUBMITTED", "CLOSED", "")

    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == f"{ticket.ticketNumber}: Declined"
    page = html_of(mail.outbox[0])
    assert "was declined" in page
    assert "Why it was declined." in page
    assert "The bus is booked for an exam trip that day." in page
    assert "The bus is booked for an exam trip that day." in mail.outbox[0].body


def test_a_request_closed_without_being_declined_is_still_just_closed(commit, requester, make_service):
    ticket = make_service(requester=requester, status="RESOLVED")

    commit(move, "service", ticket, "RESOLVED", "CLOSED")

    assert mail.outbox[0].subject == f"{ticket.ticketNumber}: Closed"
    assert "Why it was declined." not in html_of(mail.outbox[0])


def test_a_service_request_moving_to_open_sends_nothing(
    commit, requester, make_service
):
    ticket = make_service(requester=requester, status="SUBMITTED")
    commit(move, "service", ticket, "SUBMITTED", "OPEN")
    assert mail.outbox == []


# ---- safety rules -----------------------------------------------------------


def test_a_report_with_no_signed_in_requester_is_left_to_the_public_path(
    commit, make_incident
):
    incident = make_incident(source="public", status="OPEN")
    commit(move, "incident", incident, "OPEN", "IN_PROGRESS")
    assert mail.outbox == []


def test_the_same_change_is_never_emailed_twice(
    commit, requester, make_incident
):
    from ismp.requester_email import deliver_status

    incident = make_incident(requester=requester, status="OPEN")
    entry = commit(move, "incident", incident, "OPEN", "IN_PROGRESS")

    deliver_status("incident", incident.pk, entry.pk)

    assert len(mail.outbox) == 1


def test_a_user_who_turned_ticket_updates_off_gets_no_status_email(
    commit, requester, make_incident
):
    UserProfile.objects.create(user=requester, notify_ticket_updates=False)
    incident = make_incident(requester=requester, status="OPEN")
    commit(move, "incident", incident, "OPEN", "IN_PROGRESS")
    assert mail.outbox == []


def test_an_account_without_an_email_gets_no_status_email_and_no_error(
    commit, django_user_model, make_incident
):
    user = django_user_model.objects.create_user(username="noemail")
    incident = make_incident(requester=user, status="OPEN")
    commit(move, "incident", incident, "OPEN", "IN_PROGRESS")
    assert mail.outbox == []
    incident.refresh_from_db()
    assert incident.status == "IN_PROGRESS"


def test_a_failing_mail_server_never_breaks_a_status_change(
    commit, requester, make_incident, monkeypatch
):
    def boom(self, *args, **kwargs):
        raise OSError("mail server down")

    monkeypatch.setattr(
        "ismp.requester_email.EmailMultiAlternatives.send", boom
    )
    incident = make_incident(requester=requester, status="OPEN")

    commit(move, "incident", incident, "OPEN", "IN_PROGRESS")

    incident.refresh_from_db()
    assert incident.status == "IN_PROGRESS"
    log = RequesterEmailLog.objects.get(kind="status")
    assert log.sent is False


def test_the_kill_switch_stops_status_emails(
    commit, requester, make_incident, settings
):
    settings.ISMP_STATUS_EMAILS = False
    incident = make_incident(requester=requester, status="OPEN")
    commit(move, "incident", incident, "OPEN", "IN_PROGRESS")
    assert mail.outbox == []


def test_a_rolled_back_change_is_never_announced(
    django_capture_on_commit_callbacks, requester, make_incident
):
    incident = make_incident(requester=requester, status="OPEN")

    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                move("incident", incident, "OPEN", "IN_PROGRESS")
                raise RuntimeError("roll back")

    assert mail.outbox == []