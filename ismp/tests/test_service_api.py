
import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Department,
    Service,
    ServiceCategory,
    Ticket,
)


@pytest.mark.django_db
def test_create_service_returns_generated_service_ticket():
    client = APIClient()

    response = client.post(
        "/api/v1/services/",
        {
            "category": "ICT",
            "description": "Request a replacement mouse",
            "reportedBy": "Test User",
        },
        format="json",
    )

    assert response.status_code == 201, (
        f"Expected HTTP 201, got {response.status_code}. "
        f"Response: {response.data}"
    )

    assert response.data["ticketNumber"].startswith("SRV-")
    assert response.data["ticket_type"] == "SERVICE"

    ticket = Ticket.objects.get(
        ticketNumber=response.data["ticketNumber"]
    )

    assert ticket.category == "ICT"
    assert ticket.description == "Request a replacement mouse"
    assert ticket.reportedBy == "Test User"


@pytest.mark.django_db
def test_create_service_ticket_links_selected_catalogue_service():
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

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "category": "ICT",
            "description": "Request hardware for a new staff member",
            "reportedBy": "Test User",
        },
        format="json",
    )

    assert response.status_code == 201, response.data

    ticket = Ticket.objects.get(
        ticketNumber=response.data["ticketNumber"],
    )

    assert ticket.service == service
    assert response.data["service"] == service.id


@pytest.mark.django_db
def test_create_service_rejects_nonexistent_catalogue_service():
    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": 999999,
            "category": "ICT",
            "description": "Request hardware for a new staff member",
            "reportedBy": "Test User",
        },
        format="json",
    )

    assert response.status_code == 400
    assert "service" in response.data


@pytest.mark.django_db
def test_create_service_returns_validation_errors_for_missing_required_fields():
    response = APIClient().post(
        "/api/v1/services/",
        {
            "category": "ICT",
            "reportedBy": "Test User",
        },
        format="json",
    )

    assert response.status_code == 400
    assert "description" in response.data
    assert isinstance(response.data["description"], list)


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

    response = APIClient().get(
        f"/api/v1/services/{service.id}/"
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
    response = APIClient().get("/api/v1/services/999999/")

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

    client = APIClient()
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
            "service_details": service_details,
        },
        format="json",
    )

    assert response.status_code == 201, response.data

    ticket = Ticket.objects.get(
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

    service = Service.objects.create(
        name="New staff hardware provisioning",
        description="Request hardware for a new staff member.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
    )

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "category": "ICT",
            "description": "Request hardware for a new staff member.",
            "reportedBy": "Test User",
        },
        format="json",
    )

    assert response.status_code == 201, response.data

    ticket = Ticket.objects.get(
        ticketNumber=response.data["ticketNumber"],
    )

    assert ticket.service == service
    assert ticket.ticket_type == "SERVICE"
    assert ticket.status == "OPEN"
