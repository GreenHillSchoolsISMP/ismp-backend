import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def ticket_progress_data():
    user_model = get_user_model()
    requester = user_model.objects.create_user(
        username="progress-requester",
        password="test-password",
        first_name="Pat",
        last_name="Requester",
    )
    requester_profile = UserProfile.objects.create(
        user=requester,
        full_name="Pat Requester",
        role="Staff",
    )
    other_requester = user_model.objects.create_user(
        username="other-progress-requester",
        password="test-password",
    )
    department = Department.objects.create(name="Progress Facilities")
    campus = Campus.objects.create(name="Progress Kibuli")
    category = Category.objects.create(
        department=department,
        name="Electrical",
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Lighting",
        priority="P2",
        sla="8 hours",
    )
    assignee = user_model.objects.create_user(
        username="progress-technician",
        password="test-password",
        first_name="Alex",
        last_name="Technician",
    )
    UserProfile.objects.create(
        user=assignee,
        full_name="Alex Technician",
        role="Campus Action Officer",
    )
    incident = Incident.objects.create(
        requester=requester,
        assigned_to=assignee,
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Broken corridor light",
        location="Block A",
        description="The corridor light has stopped working.",
        priority="P2",
        sla="8 hours",
        ticket_number="INC-PROGRESS-0001",
        status="IN_PROGRESS",
    )
    service_request = ServiceRequest.objects.create(
        ticketNumber="REQ-PROGRESS-0001",
        ticket_type="SERVICE",
        requester=requester,
        assigned_to=assignee,
        department=department,
        campus=campus,
        category="Transport",
        title="Book a bus",
        service_location="Main reception",
        description="Please book a bus for the school trip.",
        urgency="HIGH",
        status="SUBMITTED",
        reportedBy="Pat Requester",
    )
    client = APIClient()
    client.force_authenticate(requester)
    return {
        "client": client,
        "requester": requester,
        "requester_profile": requester_profile,
        "other_requester": other_requester,
        "assignee": assignee,
        "incident": incident,
        "service_request": service_request,
        "department": department,
    }


def get_progress(client, number, **params):
    return client.get(
        reverse("ticket-progress-details", args=[number]),
        params,
    )


def test_requester_gets_incident_progress_details(ticket_progress_data):
    data = ticket_progress_data
    response = get_progress(data["client"], data["incident"].ticket_number)

    assert response.status_code == 200
    assert response.data == {
        "kind": "incident",
        "ticket_number": "INC-PROGRESS-0001",
        "title": "Broken corridor light",
        "status": "IN_PROGRESS",
        "state": "IN_PROGRESS",
        "state_label": "In Progress",
        "progress_message": (
            "Your incident is being worked on by the service team."
        ),
        "assignee": {
            "id": data["assignee"].pk,
            "name": "Alex Technician",
        },
        "requester": {
            "id": data["requester"].pk,
            "name": "Pat Requester",
        },
        "location": "Block A",
        "department": data["department"].name,
        "category": "Electrical",
        "priority": "P2",
        "urgency": "",
        "description": "The corridor light has stopped working.",
    }


def test_requester_gets_service_request_progress_details(ticket_progress_data):
    data = ticket_progress_data
    ticket = data["service_request"]
    response = get_progress(data["client"], ticket.ticketNumber)

    assert response.status_code == 200
    assert response.data == {
        "kind": "service_request",
        "ticket_number": "REQ-PROGRESS-0001",
        "title": "Book a bus",
        "status": "SUBMITTED",
        "state": "OPEN",
        "state_label": "Open",
        "progress_message": "Your request has been received.",
        "assignee": {
            "id": data["assignee"].pk,
            "name": "Alex Technician",
        },
        "requester": {
            "id": data["requester"].pk,
            "name": "Pat Requester",
        },
        "location": "Main reception",
        "department": data["department"].name,
        "category": "Transport",
        "priority": None,
        "urgency": "HIGH",
        "description": "Please book a bus for the school trip.",
    }


@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_other_requester_gets_same_not_found_response(ticket_progress_data, ticket_key):
    data = ticket_progress_data
    data["client"].force_authenticate(data["other_requester"])
    ticket = data[ticket_key]
    ticket_number = (
        ticket.ticket_number
        if isinstance(ticket, Incident)
        else ticket.ticketNumber
    )

    response = get_progress(data["client"], ticket_number)

    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}


def test_authenticated_user_gets_not_found_for_unknown_ticket(
    ticket_progress_data,
):
    response = get_progress(ticket_progress_data["client"], "REQ-NOT-FOUND")

    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}


def test_unauthenticated_request_is_rejected(ticket_progress_data):
    client = APIClient()

    response = get_progress(
        client,
        ticket_progress_data["incident"].ticket_number,
    )

    assert response.status_code in (401, 403)


def test_query_parameters_cannot_change_ticket_ownership(ticket_progress_data):
    data = ticket_progress_data
    data["client"].force_authenticate(data["other_requester"])

    response = get_progress(
        data["client"],
        data["incident"].ticket_number,
        requester_id=data["requester"].pk,
        ticket_number=data["incident"].ticket_number,
    )

    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}


@pytest.mark.parametrize("ticket_key", ["incident", "service_request"])
def test_binned_ticket_is_not_returned(ticket_progress_data, ticket_key):
    data = ticket_progress_data
    ticket = data[ticket_key]
    ticket.deleted_at = (
        ticket.created_at
        if isinstance(ticket, Incident)
        else ticket.createdAt
    )
    ticket.save(update_fields=["deleted_at"])
    ticket_number = (
        ticket.ticket_number
        if isinstance(ticket, Incident)
        else ticket.ticketNumber
    )

    response = get_progress(data["client"], ticket_number)

    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}


def test_ticket_progress_endpoint_is_documented(ticket_progress_data):
    response = ticket_progress_data["client"].get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200
    operation = response.data["paths"][
        "/api/v1/tickets/{ticket_number}/progress/"
    ]["get"]
    assert operation["tags"] == ["Tickets"]
    assert "200" in operation["responses"]
    assert "404" in operation["responses"]
