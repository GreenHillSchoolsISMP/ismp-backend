from datetime import timedelta
from unittest import mock
from urllib.parse import unquote, urlparse

import pytest
from django.core import mail, signing
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp import status_email
from ismp.ticket_closure_info import ACTION_REQUESTER_REOPENED
from ismp.audit import record_audit, record_status_change
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
    TicketFeedback,
    UserProfile,
    
)
from ismp.ticket_feedback import (
    TOKEN_SALT,
    feedback_link,
    feedback_token,
)

pytestmark = pytest.mark.django_db
APP = "https://app.example.test"


@pytest.fixture(autouse=True)
def mail_settings(monkeypatch, settings):
    monkeypatch.setattr(
        "ismp.requester_email._dispatch", lambda job, *args: job(*args)
    )
    monkeypatch.setattr(
        "ismp.status_email._dispatch",
        lambda incident_id, entry_id: status_email.deliver(incident_id, entry_id),
    )
    settings.ISMP_PUBLIC_URL = APP
    settings.ISMP_STATUS_EMAILS = True


@pytest.fixture
def requester(django_user_model):
    return django_user_model.objects.create_user(
        username="belinda", email="belinda@example.com", password="x"
    )


@pytest.fixture
def other(django_user_model):
    return django_user_model.objects.create_user(
        username="other", email="other@example.com", password="x"
    )


@pytest.fixture
def admin(django_user_model):
    user = django_user_model.objects.create_user("boss")
    UserProfile.objects.update_or_create(user=user, defaults={"role": "Administrator"})
    return user


@pytest.fixture
def department():
    return Department.objects.create(name="ICT")


@pytest.fixture
def make_incident(department):
    campus = Campus.objects.create(name="Feedback Campus", location="Kampala")
    category = Category.objects.create(name="Feedback Cat", department=department)
    sub = Subcategory.objects.create(
        category=category, name="Feedback Sub", priority="P3", sla="24 hours"
    )
    counter = {"n": 0}

    def _make(**extra):
        counter["n"] += 1
        data = {
            "category": category,
            "subcategory": sub,
            "campus": campus,
            "department": department,
            "title": "Broken projector",
            "location": "Library",
            "description": "Details",
            "priority": "P3",
            "sla": "24 hours",
            "status": "RESOLVED",
            "ticket_number": f"INC-20261119-{counter['n']:04d}",
        }
        data.update(extra)
        return Incident.objects.create(**data)

    return _make


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def url(ticket):
    return reverse("ticket-feedback", args=[ticket.ticket_number])


# ---- in the app -----------------------------------------------------------


def test_the_requester_can_rate_a_resolved_ticket(
    requester, make_incident, django_user_model
):
    resolver = django_user_model.objects.create_user("fixer")
    ticket = make_incident(requester=requester, assigned_to=resolver)

    response = client_for(requester).post(
        url(ticket), {"rating": 4, "comment": " Quick and polite "}, format="json"
    )

    assert response.status_code == 201
    saved = TicketFeedback.objects.get()
    assert (saved.rating, saved.comment, saved.channel) == (4, "Quick and polite", "app")
    assert saved.resolver == resolver
    assert saved.department == ticket.department
    assert response.data["can_rate"] is False


def test_a_closed_ticket_can_still_be_rated(requester, make_incident):
    ticket = make_incident(requester=requester, status="CLOSED")
    response = client_for(requester).post(url(ticket), {"rating": 5}, format="json")
    assert response.status_code == 201


def test_a_ticket_still_in_progress_cannot_be_rated(requester, make_incident):
    ticket = make_incident(requester=requester, status="IN_PROGRESS")
    response = client_for(requester).post(url(ticket), {"rating": 5}, format="json")
    assert response.status_code == 409
    assert TicketFeedback.objects.count() == 0


def test_a_ticket_can_be_rated_only_once(requester, make_incident):
    ticket = make_incident(requester=requester)
    client = client_for(requester)
    assert client.post(url(ticket), {"rating": 5}, format="json").status_code == 201
    assert client.post(url(ticket), {"rating": 1}, format="json").status_code == 409
    assert TicketFeedback.objects.get().rating == 5


@pytest.mark.parametrize("rating", [0, 6, "x", None])
def test_the_rating_must_be_one_to_five(requester, make_incident, rating):
    ticket = make_incident(requester=requester)
    response = client_for(requester).post(url(ticket), {"rating": rating}, format="json")
    assert response.status_code == 400


def test_someone_else_cannot_rate_or_see_the_ticket(requester, other, make_incident):
    ticket = make_incident(requester=requester)
    client = client_for(other)
    assert client.post(url(ticket), {"rating": 5}, format="json").status_code == 404
    assert client.get(url(ticket)).status_code == 404


def test_signing_in_is_required(requester, make_incident):
    ticket = make_incident(requester=requester)
    response = APIClient().post(url(ticket), {"rating": 5}, format="json")
    assert response.status_code in (401, 403)


def test_a_service_request_can_be_rated(requester):
    ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE",
        ticketNumber="REQ-20261119-0001",
        category="IT",
        title="Laptop",
        description="x",
        reportedBy="B",
        status="RESOLVED",
        requester=requester,
    )
    response = client_for(requester).post(
        reverse("ticket-feedback", args=[ticket.ticketNumber]),
        {"rating": 3},
        format="json",
    )
    assert response.status_code == 201
    assert TicketFeedback.objects.get().kind == "service"


def test_the_resolver_and_admin_can_read_but_not_rate(
    requester, admin, make_incident, django_user_model
):
    resolver = django_user_model.objects.create_user("fixer")
    ticket = make_incident(requester=requester, assigned_to=resolver)
    client_for(requester).post(url(ticket), {"rating": 2, "comment": "slow"}, format="json")

    for reader in (resolver, admin):
        response = client_for(reader).get(url(ticket))
        assert response.status_code == 200
        assert response.data["feedback"]["rating"] == 2
        assert response.data["can_rate"] is False
        post = client_for(reader).post(url(ticket), {"rating": 5}, format="json")
        assert post.status_code == 404


def test_get_says_whether_the_requester_can_rate(requester, make_incident):
    ticket = make_incident(requester=requester)
    response = client_for(requester).get(url(ticket))
    assert response.data["can_rate"] is True
    assert response.data["feedback"] is None


# ---- by email link --------------------------------------------------------


def link(token):
    return reverse("feedback-link", args=[token])


def test_the_email_link_rates_without_signing_in(requester, make_incident):
    ticket = make_incident(requester=requester)
    token = feedback_token(ticket.ticket_number)

    assert APIClient().get(link(token)).data["can_rate"] is True
    response = APIClient().post(
        link(token), {"rating": 5, "comment": "Great"}, format="json"
    )

    assert response.status_code == 201
    saved = TicketFeedback.objects.get()
    assert (saved.rating, saved.channel, saved.requester) == (5, "email", requester)
    assert APIClient().post(link(token), {"rating": 1}, format="json").status_code == 409


def test_a_forged_or_expired_link_is_refused(requester, make_incident):
    ticket = make_incident(requester=requester)
    assert APIClient().get(link("not-a-token")).status_code == 404

    wrong_salt = signing.dumps(ticket.ticket_number, salt="something-else")
    response = APIClient().post(link(wrong_salt), {"rating": 5}, format="json")
    assert response.status_code == 404

    good = signing.dumps(ticket.ticket_number, salt=TOKEN_SALT)
    assert APIClient().get(link(good)).status_code == 200

    future = timezone.now() + timedelta(days=31)
    with mock.patch("time.time", return_value=future.timestamp()):
        assert APIClient().get(link(good)).status_code == 404


def test_the_email_link_opens_the_rating_page_for_that_ticket(make_incident):
    ticket = make_incident()
    parsed = urlparse(feedback_link(ticket.ticket_number))
    assert parsed.path.startswith("/rate/")
    token = unquote(parsed.path.removeprefix("/rate/"))
    assert APIClient().get(link(token)).data["ticket_number"] == ticket.ticket_number


# ---- emails ---------------------------------------------------------------


def resolve(ticket, old, commit):
    ticket.status = "RESOLVED"
    ticket.save(update_fields=["status"])
    with commit(execute=True):
        record_status_change("incident", ticket, None, old, "RESOLVED", timezone.now())


def test_the_resolved_email_to_a_requester_asks_to_confirm_the_resolution(
    requester, make_incident, django_capture_on_commit_callbacks
):
    ticket = make_incident(requester=requester, status="IN_PROGRESS")
    resolve(ticket, "IN_PROGRESS", django_capture_on_commit_callbacks)

    message = mail.outbox[0]
    html = message.alternatives[0][0]
    assert "Confirm your resolution" in html
    assert f"{APP}/requests/{ticket.ticket_number}" in html  # footer link
    assert f"{APP}/rate/" in html
    assert f"Confirm your resolution: {APP}/rate/" in message.body


def test_other_status_emails_still_open_the_ticket(
    requester, make_incident, django_capture_on_commit_callbacks
):
    ticket = make_incident(requester=requester, status="OPEN")
    ticket.status = "IN_PROGRESS"
    ticket.save(update_fields=["status"])
    with django_capture_on_commit_callbacks(execute=True):
        record_status_change(
            "incident", ticket, None, "OPEN", "IN_PROGRESS", timezone.now()
        )

    html = mail.outbox[0].alternatives[0][0]
    assert "Open your ticket" in html
    assert "/rate/" not in html


def test_a_public_reporter_gets_the_confirm_button_instead_of_track(
    make_incident, django_capture_on_commit_callbacks
):
    ticket = make_incident(
        status="IN_PROGRESS",
        source="public",
        consent_given=True,
        reporter_email="visitor@example.com",
    )
    resolve(ticket, "IN_PROGRESS", django_capture_on_commit_callbacks)

    message = mail.outbox[0]
    html = message.alternatives[0][0]
    assert message.to == ["visitor@example.com"]
    assert "Confirm your resolution" in html
    assert "Track your report" not in html
    assert f"{APP}/rate/" in html
    assert f"{APP}/rate/" in message.body


def test_a_public_reporters_other_updates_still_say_track_your_report(
    make_incident, django_capture_on_commit_callbacks
):
    ticket = make_incident(
        status="OPEN",
        source="public",
        consent_given=True,
        reporter_email="visitor@example.com",
    )
    ticket.status = "IN_PROGRESS"
    ticket.save(update_fields=["status"])
    with django_capture_on_commit_callbacks(execute=True):
        record_status_change(
            "incident", ticket, None, "OPEN", "IN_PROGRESS", timezone.now()
        )

    html = mail.outbox[0].alternatives[0][0]
    assert "Track your report" in html
    assert "/rate/" not in html


# ---- summary --------------------------------------------------------------


def summary(user, **params):
    return client_for(user).get(reverse("feedback-summary"), params)


def test_the_summary_is_for_admins_and_department_heads_only(requester):
    assert summary(requester).status_code == 403
    response = APIClient().get(reverse("feedback-summary"))
    assert response.status_code in (401, 403)


def test_the_summary_counts_and_flags_low_ratings(requester, admin, make_incident):
    for rating, comment in ((5, ""), (4, ""), (1, "Never fixed")):
        ticket = make_incident(requester=requester)
        client_for(requester).post(
            url(ticket), {"rating": rating, "comment": comment}, format="json"
        )

    data = summary(admin).data

    assert data["count"] == 3
    assert data["average"] == pytest.approx(3.33)
    assert data["distribution"] == {"1": 1, "2": 0, "3": 0, "4": 1, "5": 1}
    assert data["by_department"][0]["department"] == "ICT"
    assert [row["comment"] for row in data["needs_attention"]] == ["Never fixed"]


def test_a_department_head_sees_only_their_department(
    requester, make_incident, django_user_model, department
):
    head = django_user_model.objects.create_user("head")
    profile, _ = UserProfile.objects.update_or_create(
        user=head, defaults={"role": "Department Head"}
    )
    profile.department = Department.objects.create(name="Estates")
    profile.save()
    ticket = make_incident(requester=requester)
    client_for(requester).post(url(ticket), {"rating": 5}, format="json")

    assert summary(head).data["count"] == 0
    profile.department = department
    profile.save()
    assert summary(head).data["count"] == 1


def test_the_summary_respects_the_date_range(requester, admin, make_incident):
    ticket = make_incident(requester=requester)
    client_for(requester).post(url(ticket), {"rating": 5}, format="json")

    assert summary(admin, **{"from": "2999-01-01"}).data["count"] == 0
    assert summary(admin, **{"from": "2000-01-01"}).data["count"] == 1
    assert summary(admin, **{"from": "bad"}).status_code == 400

def reopened_and_resolved_again(ticket, requester):
    """Records that the requester reopened the ticket. It is Resolved again."""
    record_audit(
        "incident",
        ticket,
        requester,
        ACTION_REQUESTER_REOPENED,
        field="status",
        old_value="RESOLVED",
        new_value="REOPENED",
        reason="Still not fixed",
    )


def test_a_rating_can_be_changed_after_a_reopen(
    requester, make_incident, django_user_model
):
    first = django_user_model.objects.create_user("first.officer")
    second = django_user_model.objects.create_user("second.officer")
    ticket = make_incident(requester=requester, assigned_to=first)
    client = client_for(requester)
    first_try = client.post(
        url(ticket), {"rating": 2, "comment": "Not fixed"}, format="json"
    )
    assert first_try.status_code == 201
    assert client.get(url(ticket)).data["can_change_rating"] is False

    reopened_and_resolved_again(ticket, requester)
    Incident.objects.filter(pk=ticket.pk).update(assigned_to=second)
    assert client.get(url(ticket)).data["can_change_rating"] is True

    response = client.post(
        url(ticket), {"rating": 5, "comment": "Fixed now"}, format="json"
    )

    assert response.status_code == 201
    saved = TicketFeedback.objects.get()
    assert (saved.rating, saved.comment) == (5, "Fixed now")
    assert saved.resolver == second
    entry = TicketAuditEntry.objects.get(
        action=TicketAuditEntry.ACTION_FIELD_EDITED, field="rating"
    )
    assert (entry.old_value, entry.new_value) == ("2", "5")


def test_a_rating_cannot_be_changed_while_the_ticket_is_reopened(
    requester, make_incident
):
    ticket = make_incident(requester=requester)
    client = client_for(requester)
    client.post(url(ticket), {"rating": 2}, format="json")
    reopened_and_resolved_again(ticket, requester)
    Incident.objects.filter(pk=ticket.pk).update(status="REOPENED")

    response = client.post(url(ticket), {"rating": 5}, format="json")

    assert response.status_code == 409
    assert TicketFeedback.objects.get().rating == 2


def test_only_the_requester_is_offered_the_change(requester, admin, make_incident):
    ticket = make_incident(requester=requester)
    client_for(requester).post(url(ticket), {"rating": 2}, format="json")
    reopened_and_resolved_again(ticket, requester)

    assert client_for(requester).get(url(ticket)).data["can_change_rating"] is True
    assert client_for(admin).get(url(ticket)).data["can_change_rating"] is False
