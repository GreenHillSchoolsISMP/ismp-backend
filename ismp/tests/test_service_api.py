import pytest
from rest_framework.test import APIClient

from ismp.models import Ticket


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

    print("Service API response:", response.data)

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
