from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.audit import (
    record_status_change,
    record_status_history_started,
)
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
    TicketPublicMessage,
    UserProfile,
    WorkNote,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def ticket_updates_data():
    user_model = get_user_model()
    requester = user_model.objects.create_user(
        username="updates-requester",
        password="test-password",
    )
    UserProfile.objects.create(user=requester, role="Staff")
    other_requester = user_model.objects.create_user(
        username="other-updates-requester",
        password="test-password",
    )
    department = Department.objects.create(name="Updates Facilities")
    campus = Campus.objects.create(name="Updates Kibuli")
    category = Category.objects.create(
        department=department,
        name="Updates Electrical",
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Updates Lighting",
        priority="P2",
        sla="8 hours",
    )
    incident = Incident.objects.create(
        requester=requester,
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Broken corridor light",
        location="Block A",
        description="The corridor light has stopped working.",
        priority="P2",
        sla="8 hours",
        ticket_number="INC-UPDATES-0001",
    )
    service_request = ServiceRequest.objects.create(
        ticketNumber="REQ-UPDATES-0001",
        ticket_type="SERVICE",
        requester=requester,
        department=department,
        campus=campus,
        category="Transport",
        title="Book a bus",
        service_location="Main reception",
        description="Please book a bus for the school trip.",
        urgency="HIGH",
        status="SUBMITTED",
        reportedBy="Updates Requester",
    )
    client = APIClient()
    client.force_authenticate(requester)
    return {
        "client": client,
        "requester": requester,
        "other_requester": other_requester,
        "incident": incident,
        "service_request": service_request,
        "department": department,
        "campus": campus,
        "category": category,
        "subcategory": subcategory,
    }


def updates_url(number):
    return reverse("ticket-updates", args=[number])


def test_status_changes_are_returned_newest_first(ticket_updates_data):
    data = ticket_updates_data
    incident = data["incident"]
    record_status_history_started("incident", incident)
    first_at = timezone.now()
    second_at = first_at + timedelta(minutes=1)
    record_status_change(
        "incident", incident, None, "OPEN", "IN_PROGRESS", first_at
    )
    record_status_change(
        "incident",
        incident,
        None,
        "IN_PROGRESS",
        "PENDING_PARTS",
        second_at,
        requester_visible_reason="Replacement part is being sourced.",
    )

    response = data["client"].get(updates_url(incident.ticket_number))

    assert response.status_code == 200
    assert [event["at"] for event in response.data["timeline"]] == [
        second_at,
        first_at,
    ]
    assert [event["note"] for event in response.data["timeline"]] == [
        (
            "Status changed from In Progress to Pending Parts. "
            "Reason: Replacement part is being sourced."
        ),
        "Status changed from Open to In Progress.",
    ]


def test_requester_can_add_public_message_to_owned_incident(ticket_updates_data):
    data = ticket_updates_data
    incident = data["incident"]

    response = data["client"].post(
        updates_url(incident.ticket_number),
        {"message": "I can provide access after lunch."},
        format="json",
    )

    assert response.status_code == 201
    message = TicketPublicMessage.objects.get()
    assert message.incident == incident
    assert message.service_request is None
    assert message.author == data["requester"]
    assert message.created_at is not None
    assert response.data["type"] == "public_message"
    assert response.data["label"] == "Public message"
    assert response.data["note"] == "I can provide access after lunch."

    listed = data["client"].get(updates_url(incident.ticket_number))
    assert listed.status_code == 200
    assert listed.data["timeline"][0]["note"] == (
        "I can provide access after lunch."
    )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"message": "   "},
        {"message": "x" * 1001},
        {"message": "Not a status update.", "status": "RESOLVED"},
        {"message": "Not an arbitrary event.", "type": "status_change"},
        {"message": "Not an authored-as-someone-else message.", "author": 1},
    ],
)
def test_public_message_input_rejects_invalid_or_unexpected_fields(
    ticket_updates_data,
    payload,
):
    incident = ticket_updates_data["incident"]

    response = ticket_updates_data["client"].post(
        updates_url(incident.ticket_number),
        payload,
        format="json",
    )

    assert response.status_code == 400
    assert TicketPublicMessage.objects.count() == 0


def test_messages_and_status_events_have_stable_newest_first_order(
    ticket_updates_data,
):
    data = ticket_updates_data
    ticket = data["service_request"]
    record_status_history_started("service", ticket)
    timestamp = timezone.now()
    status_event = record_status_change(
        "service", ticket, None, "SUBMITTED", "IN_PROGRESS", timestamp
    )
    public_message = TicketPublicMessage.objects.create(
        service_request=ticket,
        author=data["requester"],
        body="I have added the details.",
    )
    TicketAuditEntry.objects.filter(pk=status_event.pk).update(
        created_at=timestamp
    )
    TicketPublicMessage.objects.filter(pk=public_message.pk).update(
        created_at=timestamp
    )

    response = data["client"].get(updates_url(ticket.ticketNumber))

    assert response.status_code == 200
    assert [event["type"] for event in response.data["timeline"]] == [
        "status_change",
        "public_message",
    ]
    assert [event["at"] for event in response.data["timeline"]] == [
        timestamp,
        timestamp,
    ]


def test_service_request_updates_include_public_messages(ticket_updates_data):
    data = ticket_updates_data
    ticket = data["service_request"]
    response = data["client"].post(
        updates_url(ticket.ticketNumber),
        {"message": "Please confirm the pickup time."},
        format="json",
    )

    assert response.status_code == 201
    message = TicketPublicMessage.objects.get()
    assert message.incident is None
    assert message.service_request == ticket
    assert message.author == data["requester"]

    listed = data["client"].get(updates_url(ticket.ticketNumber))
    assert listed.status_code == 200
    assert listed.data["kind"] == "service_request"
    assert listed.data["ticket_number"] == ticket.ticketNumber
    assert listed.data["timeline"][0]["note"] == (
        "Please confirm the pickup time."
    )


def test_public_message_requires_exactly_one_ticket(ticket_updates_data):
    data = ticket_updates_data
    both_tickets = {
        "incident": data["incident"],
        "service_request": data["service_request"],
    }

    with pytest.raises(IntegrityError), transaction.atomic():
        TicketPublicMessage.objects.create(
            author=data["requester"],
            body="Invalid association.",
            **both_tickets,
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        TicketPublicMessage.objects.create(
            author=data["requester"],
            body="Missing association.",
        )


def test_updates_endpoint_requires_authentication(ticket_updates_data):
    incident = ticket_updates_data["incident"]
    response = APIClient().get(updates_url(incident.ticket_number))

    assert response.status_code in (401, 403)


@pytest.mark.parametrize(
    ("ticket_kind", "ticket_number"),
    [
        ("incident", "INC-UPDATES-0001"),
        ("service", "REQ-UPDATES-0001"),
    ],
)
def test_requester_cannot_read_or_write_another_users_updates(
    ticket_updates_data,
    ticket_kind,
    ticket_number,
):
    data = ticket_updates_data
    if ticket_kind == "incident":
        ticket = data["incident"]
    else:
        ticket = data["service_request"]
    ticket.requester = data["other_requester"]
    ticket.save(update_fields=["requester"])

    response = data["client"].get(updates_url(ticket_number))
    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}

    response = data["client"].post(
        updates_url(ticket_number),
        {"message": "Not mine."},
        format="json",
    )
    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}
    assert TicketPublicMessage.objects.count() == 0


@pytest.mark.parametrize(
    ("ticket_kind", "ticket_number"),
    [
        ("incident", "INC-UPDATES-0001"),
        ("service", "REQ-UPDATES-0001"),
    ],
)
def test_deleted_tickets_return_consistent_404(
    ticket_updates_data,
    ticket_kind,
    ticket_number,
):
    data = ticket_updates_data
    ticket = (
        data["incident"]
        if ticket_kind == "incident"
        else data["service_request"]
    )
    ticket.deleted_at = timezone.now()
    ticket.save(update_fields=["deleted_at"])

    response = data["client"].get(updates_url(ticket_number))
    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}


def test_unknown_ticket_returns_consistent_404(ticket_updates_data):
    response = ticket_updates_data["client"].get(
        updates_url("INC-UPDATES-MISSING")
    )

    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}


def test_hold_reason_is_not_invented_when_none_was_recorded(
    ticket_updates_data,
):
    data = ticket_updates_data
    incident = data["incident"]
    TicketAuditEntry.objects.create(
        incident=incident,
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        field="status",
        old_value="OPEN",
        new_value="PENDING_PARTS",
    )

    response = data["client"].get(updates_url(incident.ticket_number))

    assert response.status_code == 200
    assert response.data["timeline"][0]["note"] == (
        "Status changed from Open to Pending Parts."
    )
    assert "Reason:" not in response.data["timeline"][0]["note"]


@pytest.mark.parametrize("reason", ("", "   "))
def test_shared_status_audit_rejects_missing_hold_reason(
    ticket_updates_data,
    reason,
):
    with pytest.raises(ValueError, match="A hold reason is required"):
        record_status_change(
            "incident",
            ticket_updates_data["incident"],
            ticket_updates_data["requester"],
            "OPEN",
            "PENDING_PARTS",
            timezone.now(),
            requester_visible_reason=reason,
        )


def test_status_endpoint_records_explicit_hold_reason(ticket_updates_data):
    data = ticket_updates_data
    officer = get_user_model().objects.create_user(
        username="updates-officer",
        password="test-password",
    )
    UserProfile.objects.create(
        user=officer,
        role="Campus Action Officer",
        department=data["department"],
        campus=data["campus"],
    )
    incident = data["incident"]
    incident.assigned_to = officer
    incident.accepted_at = timezone.now()
    incident.save(update_fields=["assigned_to", "accepted_at"])
    client = APIClient()
    client.force_authenticate(officer)

    response = client.patch(
        reverse("ticket-status-update", args=[incident.ticket_number]),
        {
            "status": "PENDING_PARTS",
            "hold_reason": "A replacement part is required.",
        },
        format="json",
    )

    assert response.status_code == 200
    transition = TicketAuditEntry.objects.get(
        incident=incident,
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
    )
    assert transition.reason == "A replacement part is required."

    updates = data["client"].get(updates_url(incident.ticket_number))
    assert updates.status_code == 200
    assert updates.data["timeline"][0]["note"].endswith(
        "Reason: A replacement part is required."
    )


def test_status_endpoint_rejects_hold_reason_for_non_hold_status(
    ticket_updates_data,
):
    data = ticket_updates_data
    officer = get_user_model().objects.create_user(
        username="updates-officer-no-hold",
        password="test-password",
    )
    UserProfile.objects.create(
        user=officer,
        role="Campus Action Officer",
        department=data["department"],
        campus=data["campus"],
    )
    client = APIClient()
    client.force_authenticate(officer)

    response = client.patch(
        reverse("ticket-status-update", args=[data["incident"].ticket_number]),
        {
            "status": "IN_PROGRESS",
            "hold_reason": "Not a hold.",
        },
        format="json",
    )

    assert response.status_code == 400
    assert "hold_reason" in response.data


def test_requester_facing_endpoints_never_return_internal_work_notes(
    ticket_updates_data,
):
    data = ticket_updates_data
    incident = data["incident"]
    service_request = data["service_request"]
    private_text = "CONFIDENTIAL STAFF-ONLY WORK NOTE"
    WorkNote.objects.create(incident=incident, body=private_text)
    WorkNote.objects.create(
        service_request=service_request,
        body=private_text,
    )

    responses = [
        data["client"].get(updates_url(incident.ticket_number)),
        data["client"].get(
            reverse("ticket-progress-details", args=[incident.ticket_number])
        ),
        data["client"].get(reverse("incident-history")),
        data["client"].get(reverse("service-request-history")),
        data["client"].get(
            reverse(
                "service-request-history-details",
                args=[service_request.ticketNumber],
            )
        ),
        data["client"].get(
            reverse("service-request-details", args=[service_request.ticketNumber])
        ),
        data["client"].get(
            reverse("track-ticket", args=[incident.ticket_number])
        ),
    ]

    for response in responses:
        assert response.status_code == 200
        assert private_text not in str(response.data)
        assert "work_notes" not in str(response.data)


def test_work_notes_remain_available_only_through_staff_endpoint(
    ticket_updates_data,
):
    data = ticket_updates_data
    officer = get_user_model().objects.create_user(
        username="updates-notes-officer",
        password="test-password",
    )
    UserProfile.objects.create(
        user=officer,
        role="Campus Action Officer",
        department=data["department"],
        campus=data["campus"],
    )
    incident = data["incident"]
    WorkNote.objects.create(incident=incident, body="Internal repair detail.")
    client = APIClient()
    client.force_authenticate(officer)

    response = client.get(
        reverse("technician-ticket-notes", args=[incident.ticket_number])
    )

    assert response.status_code == 200
    assert response.data[0]["body"] == "Internal repair detail."
