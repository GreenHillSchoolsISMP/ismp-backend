from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.audit import record_audit, record_status_change
from ismp.models import Campus, Category, Department, Incident, Subcategory, UserProfile
from ismp.throttles import TrackVerifyThrottle

URL = "/api/v1/tickets/track/verify/"
CODE = "K7M2-9QXA"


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


def post(client, ticket_number, proof):
    return client.post(
        URL, {"ticket_number": ticket_number, "proof": proof}, format="json"
    )


def test_tracking_code_opens_the_ticket_in_any_case(make_incident):
    incident = make_incident(tracking_code=CODE)
    response = post(APIClient(), incident.ticket_number, "k7m2 9qxa")

    assert response.status_code == 200
    assert response.data["ticket_number"] == incident.ticket_number
    assert "tracking_code" not in response.data
    assert "reporter_email" not in response.data


def test_wrong_tracking_code_is_refused(make_incident):
    incident = make_incident(tracking_code=CODE)
    response = post(APIClient(), incident.ticket_number, "AAAA-BBBB")

    assert response.status_code == 403


def test_email_opens_the_ticket_ignoring_case_and_spaces(make_incident):
    incident = make_incident(reporter_email="jane@example.com")
    response = post(APIClient(), incident.ticket_number, "  Jane@Example.com ")

    assert response.status_code == 200


def test_phone_matches_local_and_international_forms(make_incident):
    incident = make_incident(reporter_phone="0700123456")
    response = post(APIClient(), incident.ticket_number, "+256 700 123 456")

    assert response.status_code == 200


def test_contact_details_of_another_ticket_do_not_work(make_incident):
    make_incident(reporter_email="a@example.com")
    other = make_incident(reporter_email="b@example.com")
    response = post(APIClient(), other.ticket_number, "a@example.com")

    assert response.status_code == 403


def test_ticket_without_code_or_contact_cannot_be_verified(make_incident):
    incident = make_incident()
    response = post(APIClient(), incident.ticket_number, "anything")

    assert response.status_code == 403


def test_unknown_ticket_looks_the_same_as_a_wrong_code(make_incident):
    incident = make_incident(tracking_code=CODE)
    client = APIClient()
    wrong = post(client, incident.ticket_number, "AAAA-BBBB")
    unknown = post(client, "INC-20261029-9999", "AAAA-BBBB")

    assert wrong.status_code == unknown.status_code == 403
    assert wrong.data == unknown.data


def test_five_wrong_attempts_lock_the_ticket(make_incident):
    incident = make_incident(tracking_code=CODE)
    client = APIClient()

    for _ in range(4):
        assert post(client, incident.ticket_number, "WRONG").status_code == 403
    assert post(client, incident.ticket_number, "WRONG").status_code == 429
    # While locked, even the right code is refused.
    assert post(client, incident.ticket_number, CODE).status_code == 429
    incident.refresh_from_db()
    assert incident.track_locked_until > timezone.now()


def test_lock_ends_after_fifteen_minutes(make_incident):
    incident = make_incident(
        tracking_code=CODE,
        track_locked_until=timezone.now() - timedelta(minutes=1),
    )
    response = post(APIClient(), incident.ticket_number, CODE)

    assert response.status_code == 200
    incident.refresh_from_db()
    assert incident.track_locked_until is None


def test_a_correct_answer_resets_the_failure_count(make_incident):
    incident = make_incident(tracking_code=CODE)
    client = APIClient()

    for _ in range(3):
        post(client, incident.ticket_number, "WRONG")
    assert post(client, incident.ticket_number, CODE).status_code == 200
    for _ in range(4):
        assert post(client, incident.ticket_number, "WRONG").status_code == 403


def test_failed_guesses_do_not_change_last_updated(make_incident):
    incident = make_incident(tracking_code=CODE)
    before = incident.updated_at
    post(APIClient(), incident.ticket_number, "WRONG")
    incident.refresh_from_db()

    assert incident.updated_at == before


def test_missing_fields_are_rejected(db):
    response = APIClient().post(URL, {"ticket_number": "INC-1"}, format="json")

    assert response.status_code == 400


def test_verification_is_rate_limited_per_address(db, monkeypatch):
    monkeypatch.setattr(
        TrackVerifyThrottle, "THROTTLE_RATES", {"track_verify": "2/hour"}
    )
    client = APIClient()
    post(client, "INC-0", "x")
    post(client, "INC-0", "x")

    assert post(client, "INC-0", "x").status_code == 429

TRACK_URL = "/api/v1/tickets/track/{}/"
APP_INFO_URL = "/api/v1/app-info/"


def test_existing_tickets_stay_open_to_the_old_route(make_incident):
    incident = make_incident()  # source defaults to "portal"
    response = APIClient().get(TRACK_URL.format(incident.ticket_number))

    assert response.status_code == 200
    assert response.data["ticket_number"] == incident.ticket_number


def test_public_ticket_is_closed_to_lookup_by_number(make_incident):
    incident = make_incident(source="public", tracking_code=CODE)
    response = APIClient().get(TRACK_URL.format(incident.ticket_number))

    assert response.status_code == 403
    assert response.data["verification_required"] is True
    assert "title" not in response.data


def test_public_ticket_opens_with_the_tracking_code(make_incident):
    incident = make_incident(source="public", tracking_code=CODE)
    response = post(APIClient(), incident.ticket_number, CODE)

    assert response.status_code == 200
    assert response.data["ticket_number"] == incident.ticket_number


def test_public_ticket_opens_with_the_contact_email(make_incident):
    incident = make_incident(source="public", reporter_email="jane@example.com")
    response = post(APIClient(), incident.ticket_number, "jane@example.com")

    assert response.status_code == 200


def test_unknown_ticket_still_returns_not_found(db):
    response = APIClient().get(TRACK_URL.format("INC-20261030-9999"))

    assert response.status_code == 404


def test_service_request_tracking_is_untouched(db):
    response = APIClient().get(TRACK_URL.format("REQ-20261030-9999"))

    assert response.status_code == 404


def test_report_submitted_without_login_needs_verification_to_track(
    make_incident,
):
    from ismp.models import Department

    department = Department.objects.create(name="Flow Department")
    incident = make_incident(source="public")
    incident.category.department = department
    incident.category.save()
    # The tracking code of a real submission works end to end in
    # test_public_reporting.py; here we only confirm the gate.
    response = APIClient().get(TRACK_URL.format(incident.ticket_number))

    assert response.status_code == 403


def test_app_info_announces_the_identity_check(db):
    response = APIClient().get(APP_INFO_URL)

    assert response.data["features"]["public_identity_check"] is True

def test_verified_response_carries_public_progress(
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
        tracking_code=CODE,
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

    response = post(APIClient(), incident.ticket_number, CODE)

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

def test_verified_response_shows_the_hold_reason(
    make_incident, django_user_model
):
    technician = django_user_model.objects.create_user(
        username="tech2.login@example.com", password="pass12345"
    )
    incident = make_incident(
        source="public", tracking_code=CODE, status="PENDING_PARTS"
    )
    record_status_change(
        "incident",
        incident,
        technician,
        "OPEN",
        "PENDING_PARTS",
        timezone.now(),
        requester_visible_reason="Waiting for the replacement part.",
    )

    response = post(APIClient(), incident.ticket_number, CODE)

    assert response.status_code == 200
    assert "Waiting for the replacement part." in response.data["updates"][0]["note"]
    assert response.data["current_stage"] == "On Hold"

def test_verified_response_never_leaks_private_details(
    make_incident, django_user_model
):
    technician = django_user_model.objects.create_user(
        username="tech.login@example.com", password="pass12345"
    )
    incident = make_incident(
        source="public",
        tracking_code=CODE,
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

    response = post(APIClient(), incident.ticket_number, CODE)

    text = str(response.data)
    for private in (
        "SECRET",
        "x@example.com",
        "0700123456",
        "Jane Reporter",
        "tech.login@example.com",
        CODE,
    ):
        assert private not in text

def test_every_proof_works_for_a_named_report(make_incident):
    incident = make_incident(
        source="public",
        tracking_code=CODE,
        reporter_email="x@example.com",
        reporter_phone="0700123456",
    )

    for proof in (CODE, "k7m2 9qxa", "X@Example.com", "+256 700 123 456"):
        response = post(APIClient(), incident.ticket_number, proof)
        assert response.status_code == 200


def test_an_anonymous_report_can_only_be_tracked_by_its_code(make_incident):
    incident = make_incident(source="public", tracking_code=CODE)

    assert post(APIClient(), incident.ticket_number, CODE).status_code == 200
    assert (
        post(APIClient(), incident.ticket_number, "x@example.com").status_code
        == 403
    )