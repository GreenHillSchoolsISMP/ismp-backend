
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Department,
    Service,
    ServiceCategory,
    ServiceRequest,
    TicketAuditEntry,
)
from ismp.tests.signed_in import signed_in_client

VALID_REQUEST_FORM = {
    "title": "New staff hardware request",
    "service_location": "ICT Office, Main Campus",
    "urgency": "MEDIUM",
    "business_justification": "Required for a newly appointed staff member.",
}


def create_service_request_dependencies():
    """Create the service catalogue records required by service tests."""
    department = Department.objects.create(
        name="ICT Services",
        description="Technology support",
    )

    service_category = ServiceCategory.objects.create(
        name="Hardware Support",
        description="Hardware-related services",
    )

    service = Service.objects.create(
        name="Replacement Mouse",
        description="Request replacement computer accessories.",
        category=service_category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
    )

    campus = Campus.objects.create(
        name="Service Test Campus",
        location="Kampala",
    )

    return service, campus


@pytest.mark.django_db
def test_create_service_returns_generated_service_ticket():
    client = signed_in_client()
    service, campus = create_service_request_dependencies()

    response = client.post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a replacement mouse",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )

    assert response.status_code == 201, (
        f"Expected HTTP 201, got {response.status_code}. "
        f"Response: {response.data}"
    )

    assert response.data["ticketNumber"].startswith("REQ-")
    assert response.data["ticket_type"] == "SERVICE"
    assert response.data["status"] == "SUBMITTED"
    assert response.data["createdAt"] is not None

    ticket = ServiceRequest.objects.get(
        ticketNumber=response.data["ticketNumber"],
    )

    assert ticket.category == "ICT"
    assert ticket.description == "Request a replacement mouse"
    # The server names the requester, so a client-supplied name is ignored.
    assert ticket.reportedBy != "Test User"
    assert ticket.reportedBy == ticket.requester.get_full_name()
    marker = TicketAuditEntry.objects.get(
        service_request=ticket,
        action=TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED,
    )
    assert marker.new_value == ticket.status
    assert marker.created_at == ticket.createdAt


@pytest.mark.django_db
def test_create_service_ticket_links_selected_catalogue_service():
    department = Department.objects.create(
        name="ICT Services",
        description="Technology support",
    )

    campus = Campus.objects.create(
        name="Selected Service Test Campus",
        location="Kampala",
    )

    category = ServiceCategory.objects.create(
        name="Hardware Support",
        description="Hardware-related services",
    )

    service = Service.objects.create(
        name="New staff hardware provisioning",
        description="Request hardware for a new staff member.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
    )

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "campus": campus.id,
            "service": service.id,
            "category": "ICT",
            "description": "Request hardware for a new staff member",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )

    assert response.status_code == 201, response.data

    ticket = ServiceRequest.objects.get(
        ticketNumber=response.data["ticketNumber"],
    )

    assert ticket.service == service
    assert response.data["service"] == service.id


@pytest.mark.django_db
def test_create_service_rejects_nonexistent_catalogue_service():
    _, campus = create_service_request_dependencies()

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": 999999,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request hardware for a new staff member",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )

    assert response.status_code == 400
    assert "service" in response.data


@pytest.mark.django_db
def test_create_service_returns_validation_errors_for_missing_required_fields():
    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "category": "ICT",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )

    assert response.status_code == 400
    assert "description" in response.data
    assert isinstance(response.data["description"], list)


@pytest.mark.django_db
def test_service_request_details_returns_saved_request():
    client = signed_in_client()
    service, campus = create_service_request_dependencies()

    create_response = client.post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a replacement mouse",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )

    assert create_response.status_code == 201, create_response.data

    ticket_number = create_response.data["ticketNumber"]

    response = client.get(
        f"/api/v1/services/{ticket_number}/",
    )

    assert response.status_code == 200
    assert response.data["ticketNumber"] == ticket_number
    assert response.data["ticket_type"] == "SERVICE"
    assert response.data["status"] == "SUBMITTED"
    assert response.data["category"] == "ICT"
    assert response.data["description"] == (
        "Request a replacement mouse"
    )
    assert response.data["reportedBy"] != "Test User"
    assert response.data["createdAt"] is not None
    assert response.data["resolution_summary"] == ""
    assert response.data["resolved_at"] is None
    assert response.data["closure_deadline_at"] is None
    assert response.data["closure_reminder_sent_at"] is None
    assert response.data["closed_at"] is None


@pytest.mark.django_db
def test_service_request_details_expose_resolution_and_closure_fields():
    client = signed_in_client()
    service, campus = create_service_request_dependencies()
    create_response = client.post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a replacement mouse",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )
    assert create_response.status_code == 201, create_response.data

    ticket = ServiceRequest.objects.get(
        ticketNumber=create_response.data["ticketNumber"]
    )
    resolved_at = timezone.now()
    ticket.status = "RESOLVED"
    ticket.resolution_summary = "Replaced the mouse."
    ticket.resolved_at = resolved_at
    ticket.save(update_fields=["status", "resolution_summary", "resolved_at"])

    response = client.get(f"/api/v1/services/{ticket.ticketNumber}/")

    assert response.status_code == 200
    assert response.data["resolution_summary"] == "Replaced the mouse."
    assert parse_datetime(response.data["resolved_at"]) == resolved_at
    assert response.data["closure_deadline_at"] == (
        resolved_at + timedelta(hours=48)
    )


@pytest.mark.django_db
def test_closed_service_request_detail_has_no_closure_deadline():
    client = signed_in_client()
    service, campus = create_service_request_dependencies()
    create_response = client.post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a replacement mouse",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )
    assert create_response.status_code == 201, create_response.data
    ticket = ServiceRequest.objects.get(
        ticketNumber=create_response.data["ticketNumber"]
    )
    ticket.status = "CLOSED"
    ticket.resolved_at = timezone.now()
    ticket.save(update_fields=["status", "resolved_at"])

    response = client.get(f"/api/v1/services/{ticket.ticketNumber}/")

    assert response.status_code == 200
    assert response.data["closure_deadline_at"] is None


@pytest.mark.django_db
def test_service_request_details_returns_404_for_unknown_request():
    response = signed_in_client().get(
        "/api/v1/services/REQ-NOT-FOUND/",
    )

    assert response.status_code == 404


@pytest.mark.django_db
def test_user_cannot_retrieve_another_users_service_request():
    User = get_user_model()
    service, campus = create_service_request_dependencies()

    owner = User.objects.create_user(
        username="service_owner",
        password="test-password",
    )
    other_user = User.objects.create_user(
        username="other_service_user",
        password="test-password",
    )

    owner_client = signed_in_client()
    owner_client.force_authenticate(user=owner)

    create_response = owner_client.post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Private service request",
            "reportedBy": "Service Owner",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )

    assert create_response.status_code == 201, create_response.data

    ticket_number = create_response.data["ticketNumber"]

    other_client = signed_in_client()
    other_client.force_authenticate(user=other_user)

    response = other_client.get(
        f"/api/v1/services/{ticket_number}/",
    )

    assert response.status_code == 404


@pytest.mark.django_db
def test_create_service_rejects_invalid_submission():
    client = signed_in_client()

    response = client.post(
        "/api/v1/services/",
        {
            "category": "ICT",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )

    assert response.status_code == 400
    assert "description" in response.data
    assert isinstance(response.data["description"], list)

    assert not ServiceRequest.objects.filter(
        ticket_type="SERVICE",
    ).exists()


@pytest.mark.django_db
def test_get_service_details_returns_requirements_and_form_fields():
    department = Department.objects.create(
        name="ICT Services",
        description="Technology support",
    )

    category = ServiceCategory.objects.create(
        name="Hardware Support",
        description="Hardware-related services",
    )

    form_fields = [
        {
            "name": "staff_name",
            "label": "Staff name",
            "type": "text",
            "required": True,
        }
    ]

    service = Service.objects.create(
        name="New staff hardware provisioning",
        description="Request hardware for a new staff member.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
        requirements="Provide the staff member's name and role.",
        eligibility="Available to newly appointed staff.",
        form_fields=form_fields,
    )

    response = signed_in_client().get(
        f"/api/v1/services/{service.id}/",
    )

    assert response.status_code == 200, response.data
    assert response.data["requirements"] == (
        "Provide the staff member's name and role."
    )
    assert response.data["eligibility"] == (
        "Available to newly appointed staff."
    )
    assert response.data["form_fields"] == form_fields


@pytest.mark.django_db
def test_get_service_details_returns_404_for_missing_service():
    response = signed_in_client().get("/api/v1/services/999999/")

    assert response.status_code == 404


@pytest.mark.django_db
def test_service_request_persists_details_and_all_relationships():
    User = get_user_model()
    user = User.objects.create_user(
        username="service_request_test_user",
        password="test-password-123",
    )

    department = Department.objects.create(
        name="ICT Services",
        description="Technology support",
    )

    category = ServiceCategory.objects.create(
        name="Hardware Support",
        description="Hardware-related services",
    )

    service = Service.objects.create(
        name="New staff hardware provisioning",
        description="Request hardware for a new staff member.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Test location",
    )

    service_details = {
        "staff_name": "Alex Test",
        "equipment": "Laptop",
        "business_reason": "New staff member",
    }

    client = signed_in_client()
    client.force_authenticate(user=user)

    response = client.post(
        "/api/v1/services/",
        {
            "service": service.id,
            "department": department.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a laptop for a new staff member.",
            "reportedBy": "Alex Test",
            **VALID_REQUEST_FORM,
            "service_details": service_details,
        },
        format="json",
    )

    assert response.status_code == 201, response.data

    ticket = ServiceRequest.objects.get(
        ticketNumber=response.data["ticketNumber"],
    )

    ticket.refresh_from_db()

    assert ticket.service == service
    assert ticket.department == department
    assert ticket.campus == campus
    assert ticket.requester == user
    assert ticket.service_details == service_details

    assert response.data["service"] == service.id
    assert response.data["department"] == department.id
    assert response.data["campus"] == campus.id
    assert response.data["service_details"] == service_details


@pytest.mark.django_db
def test_available_catalogue_service_can_be_submitted():
    department = Department.objects.create(
        name="ICT Services",
        description="Technology support",
    )

    category = ServiceCategory.objects.create(
        name="Hardware Support",
        description="Hardware-related services",
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Test location",
    )

    service = Service.objects.create(
        name="New staff hardware provisioning",
        description="Request hardware for a new staff member.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
    )

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request hardware for a new staff member.",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
        },
        format="json",
    )

    assert response.status_code == 201, response.data

    ticket = ServiceRequest.objects.get(
        ticketNumber=response.data["ticketNumber"],
    )

    assert ticket.service == service
    assert ticket.ticket_type == "SERVICE"
    assert ticket.status == "SUBMITTED"
