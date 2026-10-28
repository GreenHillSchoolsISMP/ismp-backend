import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Department,
    Service,
    ServiceCategory,
    ServiceRequest,
)


HISTORY_URL = "/api/v1/service-requests/"


@pytest.fixture
def service_request_data(db):
    user = User.objects.create_user(
        username="service_history_user",
        password="testpassword",
    )
    other_user = User.objects.create_user(
        username="other_service_history_user",
        password="testpassword",
    )

    campus = Campus.objects.create(
        name="Service History Campus",
        location="Kampala",
    )

    department = Department.objects.create(
        name="History ICT Department",
        description="ICT services for history tests",
    )

    category = ServiceCategory.objects.create(
        name="History Hardware Support",
        description="Hardware support for history tests",
    )

    service = Service.objects.create(
        name="Request a Replacement Laptop",
        description="Request a replacement laptop.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
    )

    user_requests = []

    for number, status_value in enumerate(
        ["OPEN", "IN_PROGRESS"],
        start=1,
    ):
        ticket = ServiceRequest.objects.create(
            ticketNumber=f"REQ-HISTORY-{number:04d}",
            ticket_type="SERVICE",
            requester=user,
            service=service,
            campus=campus,
            category="ICT",
            description=f"Service history request {number}",
            reportedBy="History Test User",
            status=status_value,
        )
        user_requests.append(ticket)

    other_request = ServiceRequest.objects.create(
        ticketNumber="REQ-HISTORY-OTHER",
        ticket_type="SERVICE",
        requester=other_user,
        service=service,
        campus=campus,
        category="ICT",
        description="Another user's private request",
        reportedBy="Other Test User",
        status="RESOLVED",
    )

    return {
        "user": user,
        "other_user": other_user,
        "campus": campus,
        "service": service,
        "user_requests": user_requests,
        "other_request": other_request,
    }


@pytest.mark.django_db
def test_service_request_history_requires_authentication():
    response = APIClient().get(HISTORY_URL)

    assert response.status_code in (401, 403)


@pytest.mark.django_db
def test_service_request_history_returns_only_own_requests(
    service_request_data,
):
    client = APIClient()
    client.force_authenticate(user=service_request_data["user"])

    response = client.get(HISTORY_URL)

    assert response.status_code == 200
    assert response.data["count"] == 2

    returned_numbers = {
        item["ticketNumber"]
        for item in response.data["results"]
    }

    assert returned_numbers == {
        "REQ-HISTORY-0001",
        "REQ-HISTORY-0002",
    }
    assert "REQ-HISTORY-OTHER" not in returned_numbers


@pytest.mark.django_db
def test_service_request_history_returns_required_fields(
    service_request_data,
):
    client = APIClient()
    client.force_authenticate(user=service_request_data["user"])

    response = client.get(HISTORY_URL)

    assert response.status_code == 200

    item = response.data["results"][0]

    assert item["ticketNumber"]
    assert item["service_name"] == "Request a Replacement Laptop"
    assert item["campus_name"] == "Service History Campus"
    assert item["createdAt"] is not None
    assert item["status"] in {"OPEN", "IN_PROGRESS"}


@pytest.mark.django_db
def test_service_request_history_filters_by_status(
    service_request_data,
):
    client = APIClient()
    client.force_authenticate(user=service_request_data["user"])

    response = client.get(HISTORY_URL, {"status": "IN_PROGRESS"})

    assert response.status_code == 200
    assert response.data["count"] == 1
    assert response.data["results"][0]["status"] == "IN_PROGRESS"


@pytest.mark.django_db
def test_service_request_history_rejects_invalid_status(
    service_request_data,
):
    client = APIClient()
    client.force_authenticate(user=service_request_data["user"])

    response = client.get(HISTORY_URL, {"status": "NOT_A_STATUS"})

    assert response.status_code == 400


@pytest.mark.django_db
def test_service_request_history_supports_pagination(
    service_request_data,
):
    user = service_request_data["user"]
    service = service_request_data["service"]
    campus = service_request_data["campus"]

    for number in range(3, 13):
        ServiceRequest.objects.create(
            ticketNumber=f"REQ-HISTORY-{number:04d}",
            ticket_type="SERVICE",
            requester=user,
            service=service,
            campus=campus,
            category="ICT",
            description=f"Pagination request {number}",
            reportedBy="History Test User",
            status="OPEN",
        )

    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get(
        HISTORY_URL,
        {"page": 1, "page_size": 5},
    )

    assert response.status_code == 200
    assert response.data["count"] == 12
    assert len(response.data["results"]) == 5
    assert response.data["next"] is not None


@pytest.mark.django_db
def test_service_request_history_details_returns_saved_request(
    service_request_data,
):
    client = APIClient()
    client.force_authenticate(user=service_request_data["user"])

    ticket = service_request_data["user_requests"][0]

    response = client.get(f"{HISTORY_URL}{ticket.ticketNumber}/")

    assert response.status_code == 200
    assert response.data["ticketNumber"] == ticket.ticketNumber
    assert response.data["service_name"] == "Request a Replacement Laptop"
    assert response.data["campus_name"] == "Service History Campus"
    assert response.data["status"] == "OPEN"


@pytest.mark.django_db
def test_user_cannot_view_another_users_service_request_details(
    service_request_data,
):
    client = APIClient()
    client.force_authenticate(user=service_request_data["user"])

    ticket = service_request_data["other_request"]

    response = client.get(f"{HISTORY_URL}{ticket.ticketNumber}/")

    assert response.status_code == 404


@pytest.mark.django_db
def test_service_request_history_details_returns_404_for_unknown_request(
    service_request_data,
):
    client = APIClient()
    client.force_authenticate(user=service_request_data["user"])

    response = client.get(f"{HISTORY_URL}REQ-NOT-FOUND/")

    assert response.status_code == 404


@pytest.mark.django_db
def test_history_and_details_return_latest_saved_status(
    service_request_data,
):
    client = APIClient()
    client.force_authenticate(user=service_request_data["user"])

    # Start with a saved request whose status is OPEN.
    ticket = service_request_data["user_requests"][0]
    assert ticket.status == "OPEN"

    # Simulate the status being updated and saved in the database.
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        status="RESOLVED",
    )

    # Confirm the history endpoint returns the latest saved status.
    history_response = client.get(HISTORY_URL)

    assert history_response.status_code == 200

    history_item = next(
        item
        for item in history_response.data["results"]
        if item["ticketNumber"] == ticket.ticketNumber
    )
    assert history_item["status"] == "RESOLVED"

    # Confirm the individual detail endpoint returns the same status.
    detail_response = client.get(
        f"{HISTORY_URL}{ticket.ticketNumber}/"
    )

    assert detail_response.status_code == 200
    assert detail_response.data["status"] == "RESOLVED"
