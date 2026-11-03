
import pytest
from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ServiceRequest,
    Subcategory,
)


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

# Service request tracking 
@pytest.fixture
def service_world(db):
    department = Department.objects.create(name="TT Service ICT")
    campus = Campus.objects.create(name="TT Service Kibuli")
    return department, campus


def make_service_request(service_world, **overrides):
    department, campus = service_world
    fields = {
        "ticket_type": "SERVICE",
        "department": department,
        "campus": campus,
        "category": "Software request",
        "title": "Install software",
        "description": "Please install",
        "reportedBy": "Requester",
        "status": "SUBMITTED",
    }
    fields.update(overrides)
    return ServiceRequest.objects.create(**fields)


def track_number(number):
    return APIClient().get(f"/api/v1/tickets/track/{number}/")


def test_service_request_number_is_tracked(service_world):
    service_request = make_service_request(service_world)

    response = track_number(service_request.ticketNumber)

    assert response.status_code == 200
    assert response.data["kind"] == "service"
    assert response.data["ticket_number"] == service_request.ticketNumber
    assert response.data["title"] == "Install software"
    assert response.data["priority"] is None
    assert response.data["sla"] is None
    assert response.data["campus_name"] == "TT Service Kibuli"
    assert response.data["progress_message"] == "Your request has been received."


@pytest.mark.parametrize(
    ("request_status", "expected_message"),
    [
        ("SUBMITTED", "Your request has been received."),
        ("PENDING_APPROVAL", "Your request is waiting for approval."),
        ("OPEN", "Your request is open and awaiting action."),
        ("IN_PROGRESS", "Your request is being worked on by the service team."),
        ("RESOLVED", "Your request has been fulfilled."),
    ],
)
def test_service_request_progress_message_matches_status(
    service_world, request_status, expected_message
):
    service_request = make_service_request(service_world, status=request_status)

    response = track_number(service_request.ticketNumber)

    assert response.data["progress_message"] == expected_message


def test_service_request_without_a_campus_is_tracked(service_world):
    service_request = make_service_request(service_world, campus=None)

    response = track_number(service_request.ticketNumber)

    assert response.status_code == 200
    assert response.data["campus_name"] is None


def test_binned_service_request_is_not_found(service_world):
    service_request = make_service_request(
        service_world, deleted_at=timezone.now()
    )

    response = track_number(service_request.ticketNumber)

    assert response.status_code == 404


def test_legacy_incident_type_ticket_is_not_found(service_world):
    legacy = make_service_request(service_world, ticket_type="INCIDENT")

    response = track_number(legacy.ticketNumber)

    assert response.status_code == 404


def test_unrecognised_prefix_falls_back_to_both_tables(service_world):
    make_service_request(service_world, ticketNumber="OLD-123")

    response = track_number("OLD-123")

    assert response.status_code == 200
    assert response.data["kind"] == "service"


def test_unknown_service_request_number_is_not_found(service_world):
    response = track_number("REQ-20990101-9999")

    assert response.status_code == 404
    assert response.data == {"error": "Ticket not found"}

@pytest.mark.django_db
def test_track_ticket_returns_display_state(tracking_incident):
    Incident.objects.filter(pk=tracking_incident.pk).update(
        status="PENDING_PARTS"
    )

    response = APIClient().get(
        f"/api/v1/tickets/track/{tracking_incident.ticket_number}/"
    )

    assert response.data["status"] == "PENDING_PARTS"
    assert response.data["state"] == "IN_PROGRESS"
    assert response.data["state_label"] == "In Progress"


@pytest.mark.django_db
def test_track_ticket_unassigned_has_no_assignee(tracking_incident):
    response = APIClient().get(
        f"/api/v1/tickets/track/{tracking_incident.ticket_number}/"
    )

    assert response.data["state"] == "OPEN"
    assert response.data["is_assigned"] is False
    assert response.data["assigned_to_name"] is None


@pytest.fixture
def assigned_incident(tracking_incident):
    officer = User.objects.create_user(
        username="trackingofficer",
        password="testpassword",
        first_name="Olivia",
        last_name="Officer",
    )
    Incident.objects.filter(pk=tracking_incident.pk).update(
        assigned_to=officer, status="IN_PROGRESS"
    )
    tracking_incident.refresh_from_db()
    return tracking_incident


def _track(incident, user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user=user)
    return client.get(f"/api/v1/tickets/track/{incident.ticket_number}/")


@pytest.mark.django_db
def test_track_ticket_hides_assignee_name_from_visitors(assigned_incident):
    response = _track(assigned_incident)

    assert response.status_code == 200
    assert response.data["is_assigned"] is True
    assert response.data["assigned_to_name"] is None


@pytest.mark.django_db
def test_track_ticket_shows_assignee_name_to_the_requester(assigned_incident):
    from ismp.campus_queue import _assignee_name

    response = _track(assigned_incident, user=assigned_incident.requester)

    assert response.data["is_assigned"] is True
    assert response.data["assigned_to_name"] == _assignee_name(
        assigned_incident.assigned_to
    )
    assert response.data["assigned_to_name"]


@pytest.mark.django_db
def test_track_ticket_hides_assignee_name_from_other_users(assigned_incident):
    stranger = User.objects.create_user(
        username="trackingstranger", password="testpassword"
    )

    response = _track(assigned_incident, user=stranger)

    assert response.data["is_assigned"] is True
    assert response.data["assigned_to_name"] is None


@pytest.mark.django_db
def test_track_ticket_shows_assignee_name_to_queue_staff(assigned_incident):
    from ismp.campus_queue import ROLE_OFFICER, _assignee_name
    from ismp.models import UserProfile

    department = Department.objects.create(name="Tracking Test Department")
    staff = User.objects.create_user(
        username="trackingstaff", password="testpassword"
    )
    UserProfile.objects.update_or_create(
        user=staff,
        defaults={
            "role": ROLE_OFFICER,
            "campus": assigned_incident.campus,
            "department": department,
        },
    )

    response = _track(assigned_incident, user=staff)

    assert response.data["assigned_to_name"] == _assignee_name(
        assigned_incident.assigned_to
    )
    assert response.data["assigned_to_name"]

PROGRESS_KEYS = ("stage_dates", "handler", "updates")


@pytest.mark.django_db
def test_track_ticket_gives_visitors_no_progress_fields(assigned_incident):
    response = _track(assigned_incident)

    assert response.status_code == 200
    for key in PROGRESS_KEYS:
        assert key not in response.data


@pytest.mark.django_db
def test_track_ticket_gives_other_users_no_progress_fields(assigned_incident):
    stranger = User.objects.create_user(
        username="progressstranger", password="testpassword"
    )

    response = _track(assigned_incident, user=stranger)

    for key in PROGRESS_KEYS:
        assert key not in response.data


@pytest.mark.django_db
def test_track_ticket_gives_the_requester_the_progress_fields(
    assigned_incident,
):
    response = _track(assigned_incident, user=assigned_incident.requester)

    for key in PROGRESS_KEYS:
        assert key in response.data
    assert response.data["updates"][-1]["label"] == "Received"
    assert response.data["stage_dates"]["open"] is not None


@pytest.mark.django_db
def test_track_ticket_gives_queue_staff_the_progress_fields(assigned_incident):
    from ismp.campus_queue import ROLE_OFFICER
    from ismp.models import UserProfile

    department = Department.objects.create(name="Progress Test Department")
    staff = User.objects.create_user(
        username="progressstaff", password="testpassword"
    )
    UserProfile.objects.update_or_create(
        user=staff,
        defaults={
            "role": ROLE_OFFICER,
            "campus": assigned_incident.campus,
            "department": department,
        },
    )

    response = _track(assigned_incident, user=staff)

    for key in PROGRESS_KEYS:
        assert key in response.data


@pytest.mark.django_db
def test_track_ticket_keeps_the_full_title_for_the_requester(
    assigned_incident,
):
    response = _track(assigned_incident, user=assigned_incident.requester)

    assert response.data["title"] == assigned_incident.title

