import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.audit import record_audit, record_status_change
from ismp.models import Campus, Category, Department, Incident, Subcategory, UserProfile
from ismp.tracking import proof_matches, verify_incident_proof

TRACK_URL = "/api/v1/tickets/track/{}/"


@pytest.fixture
def make_incident(db):
    campus = Campus.objects.create(name="Verify Campus", location="Kampala")
    category = Category.objects.create(name="Verify Category")
    subcategory = Subcategory.objects.create(
        category=category, name="Verify Sub", priority="P3", sla="24 hours"
    )
    counter = {"n": 0}

    def _make(**extra):
        counter["n"] += 1
        data = {
            "category": category,
            "subcategory": subcategory,
            "campus": campus,
            "title": "Verify test",
            "location": "Library",
            "description": "Testing.",
            "priority": "P3",
            "sla": "24 hours",
            "ticket_number": f"INC-20261029-{counter['n']:04d}",
        }
        data.update(extra)
        return Incident.objects.create(**data)

    return _make


def get(client, ticket_number):
    return client.get(TRACK_URL.format(ticket_number))


def test_a_public_ticket_opens_with_only_its_ticket_number(make_incident):
    incident = make_incident(source="public")
    response = get(APIClient(), incident.ticket_number)

    assert response.status_code == 200
    assert response.data["ticket_number"] == incident.ticket_number


def test_existing_tickets_stay_open_to_the_old_route(make_incident):
    incident = make_incident()  # source defaults to "portal"
    response = get(APIClient(), incident.ticket_number)

    assert response.status_code == 200
    assert response.data["ticket_number"] == incident.ticket_number


def test_unknown_ticket_returns_not_found(db):
    assert get(APIClient(), "INC-20261030-9999").status_code == 404


def test_service_request_tracking_is_untouched(db):
    assert get(APIClient(), "REQ-20261030-9999").status_code == 404


def test_the_verify_route_is_gone(db):
    response = APIClient().post(
        "/api/v1/tickets/track/verify/",
        {"ticket_number": "INC-1", "proof": "x"},
        format="json",
    )

    # "verify" is now read as a ticket number on the GET-only track route.
    assert response.status_code == 405


def test_a_public_response_carries_public_progress(
    make_incident, django_user_model
):
    technician = django_user_model.objects.create_user(
        username="tech.login@example.com", password="pass12345"
    )
    UserProfile.objects.update_or_create(
        user=technician, defaults={"full_name": "Ivan Mukasa"}
    )
    department = Department.objects.create(name="ICT Department")
    incident = make_incident(
        source="public",
        assigned_to=technician,
        department=department,
        title="A" * 60,
        reporter_email="x@example.com",
        reporter_phone="0700123456",
    )
    record_audit(
        "incident",
        incident,
        technician,
        "SELF_ASSIGNED",
        reason="SECRET-INTERNAL-REASON",
    )

    response = get(APIClient(), incident.ticket_number)

    assert response.status_code == 200
    data = response.data
    assert data["handler"] == {"first_name": "Ivan", "role": "ICT Department"}
    assert data["current_stage"] == "Reported"
    assert [s["stage"] for s in data["stages"]] == [
        "Reported",
        "In Progress",
        "On Hold",
        "Resolved",
        "Closed",
    ]
    assert isinstance(data["updates"], list)
    assert "SECRET" not in str(data)
    assert data["title"] == "A" * 40 + "…"


def test_a_public_response_shows_the_hold_reason(
    make_incident, django_user_model
):
    technician = django_user_model.objects.create_user(
        username="tech2.login@example.com", password="pass12345"
    )
    incident = make_incident(source="public", status="PENDING_PARTS")
    record_status_change(
        "incident",
        incident,
        technician,
        "OPEN",
        "PENDING_PARTS",
        timezone.now(),
        requester_visible_reason="Waiting for the replacement part.",
    )

    response = get(APIClient(), incident.ticket_number)

    assert response.status_code == 200
    assert "Waiting for the replacement part." in response.data["updates"][0]["note"]
    assert response.data["current_stage"] == "On Hold"


def test_a_public_response_never_leaks_private_details(
    make_incident, django_user_model
):
    technician = django_user_model.objects.create_user(
        username="tech.login@example.com", password="pass12345"
    )
    incident = make_incident(
        source="public",
        assigned_to=technician,
        reporter_name="Jane Reporter",
        reporter_email="x@example.com",
        reporter_phone="0700123456",
    )
    record_audit(
        "incident",
        incident,
        technician,
        "REASSIGNED",
        old_value="SECRET-OLD",
        new_value="SECRET-NEW",
        reason="SECRET-INTERNAL-REASON",
    )

    response = get(APIClient(), incident.ticket_number)

    text = str(response.data)
    for private in (
        "SECRET",
        "x@example.com",
        "0700123456",
        "Jane Reporter",
        "tech.login@example.com",
    ):
        assert private not in text
    assert "tracking_code" not in response.data


# The reporter's email or phone still proves a report is theirs when they
# confirm or reopen it; the tracking code no longer exists.


def test_email_matches_ignoring_case_and_spaces(make_incident):
    incident = make_incident(reporter_email="jane@example.com")

    assert proof_matches(incident, "  Jane@Example.com ")


def test_phone_matches_local_and_international_forms(make_incident):
    incident = make_incident(reporter_phone="0700123456")

    assert proof_matches(incident, "+256 700 123 456")


def test_contact_details_of_another_ticket_do_not_match(make_incident):
    make_incident(reporter_email="a@example.com")
    other = make_incident(reporter_email="b@example.com")

    assert not proof_matches(other, "a@example.com")


def test_an_anonymous_report_has_nothing_to_prove_with(make_incident):
    incident = make_incident(source="public")

    assert not proof_matches(incident, "x@example.com")
    assert not proof_matches(incident, "K7M2-9QXA")


def test_five_wrong_attempts_lock_the_ticket(make_incident):
    incident = make_incident(reporter_email="jane@example.com")

    for _ in range(4):
        assert verify_incident_proof(incident, "WRONG")[0] == 403
    assert verify_incident_proof(incident, "WRONG")[0] == 429
    # While locked, even the right answer is refused.
    assert verify_incident_proof(incident, "jane@example.com")[0] == 429
    assert incident.track_locked_until > timezone.now()
