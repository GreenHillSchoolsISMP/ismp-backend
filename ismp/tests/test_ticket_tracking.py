
import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import Campus, Category, Subcategory, Incident


@pytest.fixture
def tracking_incident():
    user = User.objects.create_user(
        username="trackinguser",
        password="testpassword",
    )

    campus = Campus.objects.create(
        name="Tracking Test Campus",
        location="Kampala",
    )

    category = Category.objects.create(
        name="Tracking Test Category",
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Tracking Test Subcategory",
        priority="P3",
        sla="24 hours",
    )

    incident = Incident.objects.create(
        requester=user,
        reporter_name="Tracking Reporter",
        reporter_email="reporter@example.com",
        reporter_phone="0700000000",
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Tracking test incident",
        location="Library",
        description="Testing ticket tracking.",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-20261011-0001",
    )

    return incident


@pytest.mark.django_db
def test_track_ticket_returns_tracking_information(tracking_incident):
    client = APIClient()

    response = client.get(
        f"/api/v1/tickets/track/{tracking_incident.ticket_number}/"
    )

    assert response.status_code == 200
    assert response.data["ticket_number"] == tracking_incident.ticket_number
    assert response.data["status"] == "OPEN"
    assert response.data["priority"] == "P3"
    assert response.data["sla"] == "24 hours"
    assert response.data["category_name"] == "Tracking Test Category"
    assert response.data["campus_name"] == "Tracking Test Campus"

    assert "reporter_email" not in response.data
    assert "reporter_phone" not in response.data
    assert response.data["title"] == "Tracking test incident"
    assert response.data["progress_message"] == (
        "Your incident has been received and is awaiting action."
    )
    assert response.data["last_updated"] is not None
    


@pytest.mark.django_db
def test_track_ticket_returns_404_for_unknown_ticket():
    client = APIClient()

    response = client.get(
        "/api/v1/tickets/track/INC-20990101-9999/"
    )

    assert response.status_code == 404
    assert response.data["error"] == "Ticket not found"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("incident_status", "expected_message"),
    [
        (
            "OPEN",
            "Your incident has been received and is awaiting action.",
        ),
        (
            "IN_PROGRESS",
            "Your incident is being worked on by the service team.",
        ),
        (
            "PENDING",
            "Your incident is pending further action or information.",
        ),
        (
            "RESOLVED",
            "Your incident has been resolved.",
        ),
        (
            "CLOSED",
            "Your incident has been closed.",
        ),
    ],
)
def test_track_ticket_progress_message_matches_status(
    tracking_incident,
    incident_status,
    expected_message,
):
    tracking_incident.status = incident_status
    tracking_incident.save()

    client = APIClient()

    response = client.get(
        f"/api/v1/tickets/track/{tracking_incident.ticket_number}/"
    )

    assert response.status_code == 200
    assert response.data["status"] == incident_status
    assert response.data["progress_message"] == expected_message

