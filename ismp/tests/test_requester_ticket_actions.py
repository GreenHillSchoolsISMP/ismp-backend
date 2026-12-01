from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.audit import record_audit, record_status_change
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Notification,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
    TicketFeedback,
    UserProfile,
)
from ismp.requester_ticket_actions import REOPEN_LIMIT_MESSAGE
from ismp.sla_escalations import MANUAL_EVENT, ROLE_ADMINISTRATOR, ROLE_SUPERVISOR
from ismp.ticket_closure import close_ticket
from ismp.ticket_closure_info import ACTION_REQUESTER_REOPENED
from ismp.ticket_feedback import feedback_token
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE

User = get_user_model()
REOPEN_REASON = "The leaking pipe is still causing water damage."


@pytest.fixture
def requester_action_tickets(db):
    department = Department.objects.create(name="Requester Actions")
    campus = Campus.objects.create(name="Requester Actions Campus")
    category = Category.objects.create(
        department=department, name="Requester Actions Category"
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Requester Actions Subcategory",
        priority="P2",
        sla="8 hours",
    )
    requester = User.objects.create_user(
        username="requester-actions-owner", password="test-password"
    )
    UserProfile.objects.create(user=requester, role="Staff")
    other_requester = User.objects.create_user(
        username="requester-actions-other", password="test-password"
    )
    resolver = User.objects.create_user(
        username="requester-actions-resolver", password="test-password"
    )
    UserProfile.objects.create(
        user=resolver,
        role="Campus Action Officer",
        campus=campus,
        department=department,
    )
    resolved_at = timezone.now()
    incident = Incident.objects.create(
        requester=requester,
        assigned_to=resolver,
        accepted_at=resolved_at,
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Leaking pipe",
        location="Block A",
        description="A pipe is leaking.",
        priority="P2",
        sla="8 hours",
        ticket_number="INC-ACTION-0001",
        status="RESOLVED",
        resolution_summary="Repaired the pipe.",
        resolved_at=resolved_at,
    )
    service_request = ServiceRequest.objects.create(
        requester=requester,
        assigned_to=resolver,
        accepted_at=resolved_at,
        department=department,
        campus=campus,
        category="Pipe repair",
        title="Repair the pipe",
        service_location="Block A",
        description="A pipe is leaking.",
        urgency="HIGH",
        reportedBy="Requester",
        ticketNumber="REQ-ACTION-0001",
        ticket_type="SERVICE",
        status="RESOLVED",
        resolution_summary="Repaired the pipe.",
        resolved_at=resolved_at,
    )
    return {
        "department": department,
        "campus": campus,
        "requester": requester,
        "other_requester": other_requester,
        "resolver": resolver,
        "incident": incident,
        "service_request": service_request,
    }


def action_url(action, ticket):
    number = (
        ticket.ticket_number
        if isinstance(ticket, Incident)
        else ticket.ticketNumber
    )
    return reverse(f"ticket-{action}", args=[number])


def link_url(action, ticket):
    number = (
        ticket.ticket_number
        if isinstance(ticket, Incident)
        else ticket.ticketNumber
    )
    return reverse(f"feedback-link-{action}", args=[feedback_token(number)])


def requester_client(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def ticket_number_of(ticket):
    return (
        ticket.ticket_number
        if isinstance(ticket, Incident)
        else ticket.ticketNumber
    )


def owner_filter_of(ticket):
    """The audit entry's foreign key to this ticket."""
    return (
        {"incident": ticket}
        if isinstance(ticket, Incident)
        else {"service_request": ticket}
    )


def confirm_once(path, data, ticket):
    """Confirm the way the app does, or the way the emailed link does."""
    if path == "link":
        return APIClient().post(link_url("confirm", ticket), {}, format="json")
    return requester_client(data["requester"]).post(
        action_url("confirm", ticket), {}, format="json"
    )


def close_automatically(ticket):
    """Run the same automatic closure the 48-hour job runs."""
    ticket.resolved_at = timezone.now() - timedelta(hours=49)
    ticket.save(update_fields=["resolved_at"])
    kind = KIND_INCIDENT if isinstance(ticket, Incident) else KIND_SERVICE
    return close_ticket(kind, ticket.pk, auto=True)


@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_requester_can_confirm_owned_resolved_tickets(
    requester_action_tickets, ticket_key
):
    data = requester_action_tickets
    ticket = data[ticket_key]

    response = requester_client(data["requester"]).post(
        action_url("confirm", ticket), {}, format="json"
    )

    assert response.status_code == 200
    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"
    assert ticket.closed_at is not None
    audit_kind = "incident" if isinstance(ticket, Incident) else "service_request"
    owner_filter = {audit_kind: ticket}
    confirmed = TicketAuditEntry.objects.get(
        **owner_filter, action="REQUESTER_CONFIRMED"
    )
    assert confirmed.actor == data["requester"]
    assert (confirmed.old_value, confirmed.new_value) == ("RESOLVED", "CLOSED")
    assert TicketAuditEntry.objects.filter(
        **owner_filter,
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        old_value="RESOLVED",
        new_value="CLOSED",
    ).exists()
    assert Notification.objects.filter(
        user=data["requester"],
        ticket_number=(
            ticket.ticket_number
            if isinstance(ticket, Incident)
            else ticket.ticketNumber
        ),
    ).count() == 1


def test_confirmation_respects_requester_notification_preference(
    requester_action_tickets,
):
    data = requester_action_tickets
    incident = data["incident"]
    UserProfile.objects.filter(user=data["requester"]).update(
        notify_ticket_updates=False
    )

    response = requester_client(data["requester"]).post(
        action_url("confirm", incident), {}, format="json"
    )

    assert response.status_code == 200
    assert not Notification.objects.filter(
        user=data["requester"], ticket_number=incident.ticket_number
    ).exists()


@pytest.mark.parametrize("action", ["confirm", "reopen"])
@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_another_user_cannot_perform_requester_actions(
    requester_action_tickets, action, ticket_key
):
    data = requester_action_tickets
    ticket = data[ticket_key]
    payload = {"reason": REOPEN_REASON} if action == "reopen" else {}

    response = requester_client(data["other_requester"]).post(
        action_url(action, ticket), payload, format="json"
    )

    assert response.status_code == 404
    ticket.refresh_from_db()
    assert ticket.status == "RESOLVED"


@pytest.mark.parametrize("action", ["confirm", "reopen"])
@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_requester_actions_require_a_live_resolved_ticket(
    requester_action_tickets, action, ticket_key
):
    data = requester_action_tickets
    ticket = data[ticket_key]
    ticket.status = "IN_PROGRESS"
    ticket.save(update_fields=["status"])
    payload = {"reason": REOPEN_REASON} if action == "reopen" else {}

    response = requester_client(data["requester"]).post(
        action_url(action, ticket), payload, format="json"
    )

    assert response.status_code == 409


def test_authenticated_unknown_ticket_uses_non_disclosing_not_found(
    requester_action_tickets,
):
    response = requester_client(requester_action_tickets["requester"]).post(
        reverse("ticket-confirm", args=["INC-ACTION-MISSING"]),
        {},
        format="json",
    )

    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}


@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_requester_reopen_records_reason_preserves_summary_and_notifies_resolver(
    requester_action_tickets, ticket_key
):
    data = requester_action_tickets
    ticket = data[ticket_key]
    original_resolved_at = ticket.resolved_at
    number = (
        ticket.ticket_number
        if isinstance(ticket, Incident)
        else ticket.ticketNumber
    )
    audit_kind = "incident" if isinstance(ticket, Incident) else "service"
    record_status_change(
        audit_kind,
        ticket,
        None,
        "IN_PROGRESS",
        "RESOLVED",
        ticket.resolved_at,
    )

    response = requester_client(data["requester"]).post(
        action_url("reopen", ticket),
        {"reason": f"  {REOPEN_REASON}  "},
        format="json",
    )

    assert response.status_code == 200
    ticket.refresh_from_db()
    assert ticket.status == "REOPENED"
    assert ticket.resolved_at == original_resolved_at
    assert ticket.resolution_summary == "Repaired the pipe."
    assert ticket.sla_clock_started_at is not None
    owner_filter = (
        {"incident": ticket}
        if isinstance(ticket, Incident)
        else {"service_request": ticket}
    )
    reopened = TicketAuditEntry.objects.get(
        **owner_filter, action="REQUESTER_REOPENED"
    )
    assert reopened.actor == data["requester"]
    assert reopened.reason == REOPEN_REASON
    assert (reopened.old_value, reopened.new_value) == (
        "RESOLVED",
        "REOPENED",
    )
    assert TicketAuditEntry.objects.filter(
        **owner_filter,
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        old_value="RESOLVED",
        new_value="REOPENED",
    ).exists()
    assert TicketAuditEntry.objects.filter(
        **owner_filter,
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        old_value="RESOLVED",
        new_value="REOPENED",
    ).exists()
    notification = Notification.objects.get(
        user=data["resolver"], ticket_number=number
    )
    assert "reopened" in notification.message.lower()
    assert REOPEN_REASON in notification.message

    updates = requester_client(data["requester"]).get(
        reverse("ticket-updates", args=[number])
    )
    assert updates.status_code == 200
    reopen_event = next(
        event
        for event in updates.data["timeline"]
        if event["label"] == "Ticket reopened"
    )
    assert REOPEN_REASON in reopen_event["note"]


def make_staff(ticket, role, username, campus=None):
    user = get_user_model().objects.create_user(
        username=username,
        password="pass-12345",
        email=f"{username}@example.com",
    )
    UserProfile.objects.update_or_create(
        user=user,
        defaults={
            "role": role,
            "campus":  campus or ticket.campus,
            "department": ticket.department,
            "full_name": username,
        },
    )
    return user


def test_reopening_without_an_assignee_notifies_the_next_tier(
    requester_action_tickets,
):
    data = requester_action_tickets
    incident = data["incident"]
    incident.assigned_to = None
    incident.save(update_fields=["assigned_to"])
    supervisor = make_staff(incident, ROLE_SUPERVISOR, "reopen-supervisor")

    response = requester_client(data["requester"]).post(
        action_url("reopen", incident),
        {"reason": REOPEN_REASON},
        format="json",
    )

    assert response.status_code == 200
    assert Notification.objects.filter(
        user=supervisor, ticket_number=incident.ticket_number
    ).count() == 1
    assert not Notification.objects.filter(
        user=data["resolver"], ticket_number=incident.ticket_number
    ).exists()
    assert IncidentSlaEscalation.objects.filter(
        incident=incident, event_type=MANUAL_EVENT[2]
    ).exists()

def test_reopening_respects_assigned_resolver_notification_preference(
    requester_action_tickets,
):
    data = requester_action_tickets
    UserProfile.objects.filter(user=data["resolver"]).update(
        notify_ticket_updates=False
    )

    response = requester_client(data["requester"]).post(
        action_url("reopen", data["incident"]),
        {"reason": REOPEN_REASON},
        format="json",
    )

    assert response.status_code == 200
    assert not Notification.objects.filter(
        ticket_number=data["incident"].ticket_number
    ).exists()


@pytest.mark.parametrize("payload", [{}, {"reason": "   "}, {"reason": "x" * 2001}])
def test_reopen_requires_a_trimmed_reason_within_length_limit(
    requester_action_tickets, payload
):
    ticket = requester_action_tickets["incident"]

    response = requester_client(requester_action_tickets["requester"]).post(
        action_url("reopen", ticket), payload, format="json"
    )

    assert response.status_code == 400
    ticket.refresh_from_db()
    assert ticket.status == "RESOLVED"
    assert not TicketAuditEntry.objects.filter(
        incident=ticket, action="REQUESTER_REOPENED"
    ).exists()


@pytest.mark.parametrize("action", ["confirm", "reopen"])
def test_anonymous_incident_action_requires_valid_ticket_proof(
    requester_action_tickets, action
):
    data = requester_action_tickets
    incident = data["incident"]
    incident.requester = None
    incident.source = "public"
    incident.reporter_email = "jane@example.com"
    incident.save(update_fields=["requester", "source", "reporter_email"])
    payload = {"proof": "wrong"}
    if action == "reopen":
        payload["reason"] = REOPEN_REASON
    client = APIClient()

    rejected = client.post(
        action_url(action, incident), payload, format="json"
    )
    assert rejected.status_code == 403
    payload["proof"] = " Jane@Example.com "
    accepted = client.post(
        action_url(action, incident), payload, format="json"
    )
    assert accepted.status_code == 200


def test_anonymous_action_with_missing_proof_is_rejected(
    requester_action_tickets,
):
    incident = requester_action_tickets["incident"]
    incident.requester = None
    incident.source = "public"
    incident.reporter_email = "jane@example.com"
    incident.save(update_fields=["requester", "source", "reporter_email"])

    response = APIClient().post(
        action_url("confirm", incident), {}, format="json"
    )

    assert response.status_code == 403
    incident.refresh_from_db()
    assert incident.track_failed_attempts == 1


def test_anonymous_action_proof_is_ticket_specific(requester_action_tickets):
    incident = requester_action_tickets["incident"]
    incident.requester = None
    incident.source = "public"
    incident.reporter_email = "jane@example.com"
    incident.save(update_fields=["requester", "source", "reporter_email"])
    other = Incident.objects.create(
        category=incident.category,
        subcategory=incident.subcategory,
        campus=incident.campus,
        title="Other pipe",
        location="Block B",
        description="Another leak.",
        priority="P2",
        sla="8 hours",
        ticket_number="INC-ACTION-0002",
        source="public",
        status="RESOLVED",
        resolved_at=timezone.now(),
    )

    response = APIClient().post(
        action_url("confirm", other),
        {"proof": incident.reporter_email},
        format="json",
    )

    assert response.status_code == 403
    assert response.data == {"error": (
        "We could not verify those details. "
        "Check your ticket number and try again."
    )}


def test_anonymous_action_uses_shared_tracking_lockout(
    requester_action_tickets,
):
    incident = requester_action_tickets["incident"]
    incident.requester = None
    incident.source = "public"
    incident.reporter_email = "jane@example.com"
    incident.save(update_fields=["requester", "source", "reporter_email"])
    client = APIClient()

    for _ in range(4):
        response = client.post(
            action_url("confirm", incident),
            {"proof": "wrong"},
            format="json",
        )
        assert response.status_code == 403
    locked = client.post(
        action_url("confirm", incident),
        {"proof": "wrong"},
        format="json",
    )
    correct_but_locked = client.post(
        action_url("confirm", incident),
        {"proof": incident.reporter_email},
        format="json",
    )

    assert locked.status_code == correct_but_locked.status_code == 429
    incident.refresh_from_db()
    assert incident.track_locked_until is not None
    assert incident.status == "RESOLVED"


@pytest.mark.parametrize("action", ["confirm", "reopen"])
def test_anonymous_service_request_actions_are_rejected(
    requester_action_tickets, action
):
    ticket = requester_action_tickets["service_request"]
    payload = {"proof": "anything"}
    if action == "reopen":
        payload["reason"] = REOPEN_REASON

    response = APIClient().post(
        action_url(action, ticket), payload, format="json"
    )

    assert response.status_code == 403
    ticket.refresh_from_db()
    assert ticket.status == "RESOLVED"


def test_action_retry_or_conflicting_action_does_not_duplicate_effects(
    requester_action_tickets,
):
    data = requester_action_tickets
    incident = data["incident"]
    client = requester_client(data["requester"])

    first = client.post(action_url("confirm", incident), {}, format="json")
    second = client.post(action_url("confirm", incident), {}, format="json")
    reopen = client.post(
        action_url("reopen", incident),
        {"reason": REOPEN_REASON},
        format="json",
    )

    assert first.status_code == 200
    assert second.status_code == reopen.status_code == 409
    assert TicketAuditEntry.objects.filter(
        incident=incident, action="REQUESTER_CONFIRMED"
    ).count() == 1
    # Confirming tells the requester and the person who did the work, once each.
    for person in (data["requester"], data["resolver"]):
        assert Notification.objects.filter(
            user=person, ticket_number=incident.ticket_number
        ).count() == 1


# ---- a ticket can only be confirmed once ---------------------------------


@pytest.mark.parametrize("path", ["app", "link"])
@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_confirming_a_closed_ticket_is_refused_and_changes_nothing(
    requester_action_tickets, path, ticket_key
):
    data = requester_action_tickets
    ticket = data[ticket_key]
    number = ticket_number_of(ticket)

    first = confirm_once(path, data, ticket)
    assert first.status_code == 200
    ticket.refresh_from_db()
    closed_at = ticket.closed_at
    notifications = Notification.objects.filter(ticket_number=number).count()

    # A double click or a second visit to the same email link.
    second = confirm_once(path, data, ticket)

    assert second.status_code == 409
    assert second.data == {
        "code": "ticket_already_closed",
        "detail": f"Ticket {number} has been confirmed and closed.",
        "ticket_number": number,
        "closed_by": "requester",
    }
    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"
    assert ticket.closed_at == closed_at
    assert TicketAuditEntry.objects.filter(
        **owner_filter_of(ticket), action="REQUESTER_CONFIRMED"
    ).count() == 1
    assert TicketAuditEntry.objects.filter(
        **owner_filter_of(ticket),
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        old_value="RESOLVED",
        new_value="CLOSED",
    ).count() == 1
    assert Notification.objects.filter(ticket_number=number).count() == notifications


@pytest.mark.parametrize("path", ["app", "link"])
def test_a_ticket_that_closed_itself_does_not_claim_the_requester_confirmed(
    requester_action_tickets, path
):
    data = requester_action_tickets
    ticket = data["incident"]
    assert close_automatically(ticket) is not None
    ticket.refresh_from_db()
    closed_at = ticket.closed_at

    response = confirm_once(path, data, ticket)

    assert response.status_code == 409
    assert response.data["code"] == "ticket_already_closed"
    assert response.data["closed_by"] == "auto"
    assert response.data["detail"] == (
        f"Ticket {ticket.ticket_number} has been closed."
    )
    ticket.refresh_from_db()
    assert ticket.closed_at == closed_at
    assert not TicketAuditEntry.objects.filter(
        incident=ticket, action="REQUESTER_CONFIRMED"
    ).exists()
    assert Notification.objects.filter(
        user=data["requester"], ticket_number=ticket.ticket_number
    ).count() == 1


def test_a_reopened_and_resolved_ticket_can_be_confirmed_again(
    requester_action_tickets,
):
    data = requester_action_tickets
    ticket = data["incident"]
    client = requester_client(data["requester"])

    reopened = client.post(
        action_url("reopen", ticket), {"reason": REOPEN_REASON}, format="json"
    )
    assert reopened.status_code == 200

    # The team works on it and resolves it again.
    ticket.refresh_from_db()
    ticket.status = "RESOLVED"
    ticket.resolved_at = timezone.now()
    ticket.save(update_fields=["status", "resolved_at"])

    confirmed = client.post(action_url("confirm", ticket), {}, format="json")
    assert confirmed.status_code == 200
    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"
    assert TicketAuditEntry.objects.filter(
        incident=ticket, action="REQUESTER_CONFIRMED"
    ).count() == 1

    again = client.post(action_url("confirm", ticket), {}, format="json")
    assert again.status_code == 409
    assert again.data["code"] == "ticket_already_closed"


def test_the_feedback_payload_reports_who_closed_the_ticket(
    requester_action_tickets,
):
    data = requester_action_tickets
    ticket = data["incident"]
    link = reverse("feedback-link", args=[feedback_token(ticket.ticket_number)])

    before = APIClient().get(link)
    assert before.status_code == 200
    assert before.data["status"] == "RESOLVED"
    assert before.data["closed_by"] is None

    requester_client(data["requester"]).post(
        action_url("confirm", ticket), {}, format="json"
    )

    after = APIClient().get(link)
    assert after.status_code == 200
    assert after.data["status"] == "CLOSED"
    assert after.data["closed_by"] == "requester"
    # The page shows only the ticket number and title; nothing else is added.
    assert set(after.data) == {
        "can_change_rating",
        "ticket_number",
        "title",
        "kind",
        "status",
        "closed_by",
        "department",
        "can_rate",
        "feedback",
    }


def test_the_feedback_payload_says_when_a_ticket_closed_itself(
    requester_action_tickets,
):
    ticket = requester_action_tickets["incident"]
    close_automatically(ticket)

    response = APIClient().get(
        reverse("feedback-link", args=[feedback_token(ticket.ticket_number)])
    )

    assert response.status_code == 200
    assert response.data["status"] == "CLOSED"
    assert response.data["closed_by"] == "auto"


def test_public_tracking_timeline_displays_reopen_reason(
    requester_action_tickets,
):
    incident = requester_action_tickets["incident"]
    incident.requester = None
    incident.source = "public"
    incident.reporter_email = "jane@example.com"
    incident.save(update_fields=["requester", "source", "reporter_email"])

    response = APIClient().post(
        action_url("reopen", incident),
        {"proof": incident.reporter_email, "reason": REOPEN_REASON},
        format="json",
    )
    assert response.status_code == 200

    tracked = APIClient().get(
        reverse("track-ticket", args=[incident.ticket_number])
    )
    assert tracked.status_code == 200
    reopened = next(
        event
        for event in tracked.data["updates"]
        if event["label"] == "Reopened by the requester"
    )
    assert reopened["note"] == f"Reason: {REOPEN_REASON}"


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Row-lock concurrency requires PostgreSQL.",
)
def test_confirmation_and_reopening_race_allows_only_one_action(
    requester_action_tickets,
):
    data = requester_action_tickets
    incident = data["incident"]
    barrier = Barrier(2)

    def perform(action, payload):
        close_old_connections()
        try:
            client = requester_client(data["requester"])
            barrier.wait()
            response = client.post(
                action_url(action, incident), payload, format="json"
            )
            return response.status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda item: perform(*item),
                (
                    ("confirm", {}),
                    ("reopen", {"reason": REOPEN_REASON}),
                ),
            )
        )

    assert sorted(results) == [200, 409]


# ---- a good rating means the ticket can only be closed --------------------


def give_rating(ticket, rating):
    return TicketFeedback.objects.create(
        ticket_number=(
            ticket.ticket_number
            if isinstance(ticket, Incident)
            else ticket.ticketNumber
        ),
        kind="incident" if isinstance(ticket, Incident) else "service",
        rating=rating,
    )


@pytest.mark.parametrize("rating", [3, 4, 5])
@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_a_rating_of_three_or_more_only_allows_closing(
    requester_action_tickets, rating, ticket_key
):
    data = requester_action_tickets
    ticket = data[ticket_key]
    give_rating(ticket, rating)

    reopened = requester_client(data["requester"]).post(
        action_url("reopen", ticket), {"reason": REOPEN_REASON}, format="json"
    )

    assert reopened.status_code == 409
    assert f"{rating} out of 5" in reopened.data["detail"]
    ticket.refresh_from_db()
    assert ticket.status == "RESOLVED"
    owner_filter = (
        {"incident": ticket}
        if isinstance(ticket, Incident)
        else {"service_request": ticket}
    )
    assert not TicketAuditEntry.objects.filter(
        **owner_filter, action="REQUESTER_REOPENED"
    ).exists()

    closed = requester_client(data["requester"]).post(
        action_url("confirm", ticket), {}, format="json"
    )
    assert closed.status_code == 200
    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"


@pytest.mark.parametrize("rating", [1, 2])
def test_a_low_rating_still_allows_reopening(requester_action_tickets, rating):
    data = requester_action_tickets
    ticket = data["incident"]
    give_rating(ticket, rating)

    response = requester_client(data["requester"]).post(
        action_url("reopen", ticket), {"reason": REOPEN_REASON}, format="json"
    )

    assert response.status_code == 200
    ticket.refresh_from_db()
    assert ticket.status == "REOPENED"


# ---- the same two actions from the email link -----------------------------


@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_the_email_link_confirms_without_signing_in(
    requester_action_tickets, ticket_key
):
    ticket = requester_action_tickets[ticket_key]

    response = APIClient().post(link_url("confirm", ticket), {}, format="json")

    assert response.status_code == 200
    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"
    assert ticket.closed_at is not None


def test_a_public_reporter_confirms_from_the_email_link(
    requester_action_tickets,
):
    incident = requester_action_tickets["incident"]
    incident.requester = None
    incident.source = "public"
    incident.reporter_email = "jane@example.com"
    incident.save(update_fields=["requester", "source", "reporter_email"])

    response = APIClient().post(link_url("confirm", incident), {}, format="json")

    assert response.status_code == 200
    incident.refresh_from_db()
    assert incident.status == "CLOSED"


@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_the_email_link_reopens_with_its_reason_and_notifies_the_resolver(
    requester_action_tickets, ticket_key
):
    data = requester_action_tickets
    ticket = data[ticket_key]

    response = APIClient().post(
        link_url("reopen", ticket),
        {"reason": f"  {REOPEN_REASON}  "},
        format="json",
    )

    assert response.status_code == 200
    ticket.refresh_from_db()
    assert ticket.status == "REOPENED"
    owner_filter = (
        {"incident": ticket}
        if isinstance(ticket, Incident)
        else {"service_request": ticket}
    )
    reopened = TicketAuditEntry.objects.get(
        **owner_filter, action="REQUESTER_REOPENED"
    )
    assert reopened.actor is None
    assert reopened.reason == REOPEN_REASON
    number = (
        ticket.ticket_number
        if isinstance(ticket, Incident)
        else ticket.ticketNumber
    )
    assert Notification.objects.filter(
        user=data["resolver"], ticket_number=number
    ).count() == 1


@pytest.mark.parametrize("action", ["confirm", "reopen"])
def test_a_forged_email_link_is_refused(requester_action_tickets, action):
    ticket = requester_action_tickets["incident"]
    payload = {"reason": REOPEN_REASON} if action == "reopen" else {}

    response = APIClient().post(
        reverse(f"feedback-link-{action}", args=["not-a-token"]),
        payload,
        format="json",
    )

    assert response.status_code == 404
    assert response.data == {
        "detail": "This feedback link is not valid or has expired."
    }
    ticket.refresh_from_db()
    assert ticket.status == "RESOLVED"


def test_the_email_link_reopen_needs_a_reason(requester_action_tickets):
    ticket = requester_action_tickets["incident"]

    response = APIClient().post(link_url("reopen", ticket), {}, format="json")

    assert response.status_code == 400
    ticket.refresh_from_db()
    assert ticket.status == "RESOLVED"


@pytest.mark.parametrize("action", ["confirm", "reopen"])
def test_the_email_link_only_acts_while_awaiting_confirmation(
    requester_action_tickets, action
):
    ticket = requester_action_tickets["incident"]
    ticket.status = "IN_PROGRESS"
    ticket.save(update_fields=["status"])
    payload = {"reason": REOPEN_REASON} if action == "reopen" else {}

    response = APIClient().post(link_url(action, ticket), payload, format="json")

    assert response.status_code == 409


@pytest.mark.parametrize("rating", [3, 5])
def test_the_email_link_also_stops_reopening_after_a_good_rating(
    requester_action_tickets, rating
):
    ticket = requester_action_tickets["incident"]
    give_rating(ticket, rating)

    response = APIClient().post(
        link_url("reopen", ticket), {"reason": REOPEN_REASON}, format="json"
    )

    assert response.status_code == 409
    ticket.refresh_from_db()
    assert ticket.status == "RESOLVED"

def test_a_third_reopen_is_refused(requester_action_tickets):
    data = requester_action_tickets
    incident = data["incident"]
    for _ in range(2):
        record_audit(
            "incident",
            incident,
            data["requester"],
            ACTION_REQUESTER_REOPENED,
            field="status",
            old_value="RESOLVED",
            new_value="REOPENED",
            reason="An earlier reopen",
        )

    response = requester_client(data["requester"]).post(
        action_url("reopen", incident),
        {"reason": REOPEN_REASON},
        format="json",
    )

    assert response.status_code == 409
    assert response.data["detail"] == REOPEN_LIMIT_MESSAGE
    incident.refresh_from_db()
    assert incident.status == "RESOLVED"


def test_reopening_goes_to_tier_three_when_nobody_is_at_tier_two(
    requester_action_tickets,
):
    data = requester_action_tickets
    incident = data["incident"]
    admin = make_staff(incident, ROLE_ADMINISTRATOR, "reopen-admin")

    response = requester_client(data["requester"]).post(
        action_url("reopen", incident),
        {"reason": REOPEN_REASON},
        format="json",
    )

    assert response.status_code == 200
    assert Notification.objects.filter(
        user=admin, ticket_number=incident.ticket_number
    ).count() == 1
    assert IncidentSlaEscalation.objects.filter(
        incident=incident, event_type=MANUAL_EVENT[3]
    ).exists()

def test_reopening_tells_the_departments_supervisors_on_another_campus_as_a_last_resort(
    requester_action_tickets,
):
    data = requester_action_tickets
    incident = data["incident"]
    other_campus = Campus.objects.create(name="Other campus for reopen")
    supervisor = make_staff(
        incident,
        ROLE_SUPERVISOR,
        "other-campus-supervisor",
        campus=other_campus,
    )

    response = requester_client(data["requester"]).post(
        action_url("reopen", incident),
        {"reason": REOPEN_REASON},
        format="json",
    )

    assert response.status_code == 200
    assert Notification.objects.filter(
        user=supervisor, ticket_number=incident.ticket_number
    ).count() == 1
    assert IncidentSlaEscalation.objects.filter(
        incident=incident, event_type=MANUAL_EVENT[3]
    ).exists()


def test_reopening_still_works_when_nobody_is_set_up_to_be_told(
    requester_action_tickets, caplog
):
    data = requester_action_tickets
    incident = data["incident"]

    response = requester_client(data["requester"]).post(
        action_url("reopen", incident),
        {"reason": REOPEN_REASON},
        format="json",
    )

    assert response.status_code == 200
    incident.refresh_from_db()
    assert incident.status == "REOPENED"
    assert "has nobody to tell" in caplog.text

def test_the_next_tier_is_told_who_handled_the_ticket(requester_action_tickets):
    data = requester_action_tickets
    incident = data["incident"]
    supervisor = make_staff(incident, ROLE_SUPERVISOR, "tier-two-lead")

    response = requester_client(data["requester"]).post(
        action_url("reopen", incident),
        {"reason": REOPEN_REASON},
        format="json",
    )

    assert response.status_code == 200
    lead_note = Notification.objects.get(
        user=supervisor, ticket_number=incident.ticket_number
    )
    assert "needs assigning" in lead_note.title
    assert "Last handled by" in lead_note.message
    assert REOPEN_REASON in lead_note.message
    officer_note = Notification.objects.get(
        user=data["resolver"], ticket_number=incident.ticket_number
    )
    assert "next tier" in officer_note.message