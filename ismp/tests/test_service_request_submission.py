"""Tests for submitting a validated service request.

Covers the submission contract: the returned request number and confirmation
details, persistence of the request and its service-specific specifications,
the opening status, service availability, database failure handling and the
retry protection that stops a repeated submission creating a second request.
"""

from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.db import DatabaseError, IntegrityError
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import  RoutingRule

from ismp.idempotency import REPLAY_HEADER
from ismp.models import (
    Campus,
    Department,
    Service,
    ServiceCategory,
    ServiceRequest,
)
from ismp.tests.signed_in import signed_in_client

SUBMIT_URL = "/api/v1/services/"


def create_catalogue_service(
    *,
    name="New staff hardware",
    requires_purchase=False,
    is_active=True,
    form_fields=None,
):
    department = Department.objects.create(
        name=f"{name} department",
        description="Technology support",
    )

    category = ServiceCategory.objects.create(
        name=f"{name} category",
        description="Hardware-related services",
    )

    service = Service.objects.create(
        name=name,
        description="Request hardware for a new staff member.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
        requires_purchase=requires_purchase,
        is_active=is_active,
        form_fields=form_fields or [],
    )

    campus = Campus.objects.create(
        name=f"{name} campus",
        location="Kampala",
    )

    return service, campus, department


def submission_payload(service, campus, **overrides):
    payload = {
        "service": service.id,
        "campus": campus.id,
        "category": "ICT",
        "description": "Please provide a laptop for the new teacher.",
        "title": "Laptop for new teacher",
        "service_location": "Block B staff room",
        "urgency": "HIGH",
        "business_justification": "The new teacher starts on Monday.",
        "reportedBy": "Someone Else",
    }
    payload.update(overrides)
    return payload


@pytest.mark.django_db
def test_submission_returns_request_number_and_confirmation_details():
    service, campus, _ = create_catalogue_service()

    response = signed_in_client().post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )

    assert response.status_code == 201, response.data

    assert response.data["ticketNumber"].startswith("REQ-")
    assert response.data["ticket_type"] == "SERVICE"
    assert response.data["status"] == "SUBMITTED"
    assert response.data["service_name"] == service.name
    assert response.data["campus_name"] == campus.name
    assert response.data["title"] == "Laptop for new teacher"
    assert response.data["createdAt"] is not None


@pytest.mark.django_db
def test_submission_persists_request_and_service_specifications():
    service, campus, department = create_catalogue_service(
        form_fields=[
            {
                "key": "quantity",
                "label": "Quantity",
                "type": "number",
                "required": True,
                "min": 1,
                "max": 10,
            },
            {
                "key": "requested_date",
                "label": "Date needed",
                "type": "date",
                "required": True,
            },
        ]
    )

    response = signed_in_client().post(
        SUBMIT_URL,
        submission_payload(
            service,
            campus,
            service_details={"quantity": 2, "requested_date": "2025-03-03"},
        ),
        format="json",
    )

    assert response.status_code == 201, response.data

    ticket = ServiceRequest.objects.get(ticketNumber=response.data["ticketNumber"])

    assert ticket.ticket_type == "SERVICE"
    assert ticket.service == service
    assert ticket.campus == campus
    assert ticket.department == department
    assert ticket.title == "Laptop for new teacher"
    assert ticket.description == (
        "Please provide a laptop for the new teacher."
    )
    assert ticket.service_location == "Block B staff room"
    assert ticket.urgency == "HIGH"
    assert ticket.business_justification == (
        "The new teacher starts on Monday."
    )
    assert ticket.service_details == {
        "quantity": 2,
        "requested_date": "2025-03-03",
    }


@pytest.mark.django_db
def test_submission_records_the_acting_user_as_the_requester():
    service, campus, _ = create_catalogue_service()
    acting_user = get_user_model().objects.create_user(
        username="jane.doe",
        password="secret",
        first_name="Jane",
        last_name="Doe",
    )

    client = signed_in_client()
    client.force_authenticate(user=acting_user)

    response = client.post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )

    assert response.status_code == 201, response.data

    ticket = ServiceRequest.objects.get(ticketNumber=response.data["ticketNumber"])

    assert ticket.requester == acting_user
    # The client-supplied name must not decide who owns the request.
    assert ticket.reportedBy == "Jane Doe"
    assert response.data["reportedBy"] == "Jane Doe"


@pytest.mark.django_db
def test_each_submission_gets_a_distinct_request_number():
    service, campus, _ = create_catalogue_service()
    client = signed_in_client()

    first = client.post(
        SUBMIT_URL,
        submission_payload(service, campus, title="Laptop one"),
        format="json",
    )
    second = client.post(
        SUBMIT_URL,
        submission_payload(service, campus, title="Laptop two"),
        format="json",
    )

    assert first.status_code == 201, first.data
    assert second.status_code == 201, second.data

    assert first.data["ticketNumber"] != second.data["ticketNumber"]
    assert ServiceRequest.objects.filter(
        ticketNumber=first.data["ticketNumber"]
    ).count() == 1
    assert ServiceRequest.objects.filter(
        ticketNumber=second.data["ticketNumber"]
    ).count() == 1


@pytest.mark.django_db
def test_service_needing_purchase_opens_as_pending_approval():
    service, campus, _ = create_catalogue_service(requires_purchase=True)

    response = signed_in_client().post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )

    assert response.status_code == 201, response.data
    assert response.data["status"] == "PENDING_APPROVAL"


@pytest.mark.django_db
def test_submission_to_an_unavailable_service_is_rejected():
    service, campus, _ = create_catalogue_service(is_active=False)

    response = signed_in_client().post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )

    assert response.status_code == 400, response.data
    assert "service" in response.data
    assert ServiceRequest.objects.count() == 0


@pytest.mark.django_db
def test_unavailable_service_is_hidden_from_the_catalogue():
    available, _, _ = create_catalogue_service(name="Available service")
    create_catalogue_service(name="Withdrawn service", is_active=False)

    response = signed_in_client().get(SUBMIT_URL)

    assert response.status_code == 200

    names = [entry["name"] for entry in response.data]

    assert available.name in names
    assert "Withdrawn service" not in names


@pytest.mark.django_db
def test_invalid_submission_returns_field_errors_and_saves_nothing():
    service, campus, _ = create_catalogue_service()

    payload = submission_payload(service, campus)
    payload.pop("title")
    payload.pop("service_location")

    response = signed_in_client().post(SUBMIT_URL, payload, format="json")

    assert response.status_code == 400, response.data
    assert "title" in response.data
    assert "service_location" not in response.data
    assert ServiceRequest.objects.count() == 0

@pytest.mark.django_db
def test_urgency_and_justification_are_optional():
    service, campus, _ = create_catalogue_service()

    payload = submission_payload(service, campus)
    payload.pop("urgency", None)
    payload.pop("business_justification", None)

    response = signed_in_client().post(SUBMIT_URL, payload, format="json")

    assert response.status_code == 201, response.data


@pytest.mark.django_db
def test_repeated_submission_with_the_same_key_reuses_the_first_request():
    service, campus, _ = create_catalogue_service()
    client = signed_in_client()

    first = client.post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
        headers={"Idempotency-Key": "submit-0001"},
    )

    assert first.status_code == 201, first.data
    assert REPLAY_HEADER not in first

    second = client.post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
        headers={"Idempotency-Key": "submit-0001"},
    )

    assert second.status_code == 201, second.data
    assert second[REPLAY_HEADER] == "true"
    assert second.data["ticketNumber"] == first.data["ticketNumber"]
    assert ServiceRequest.objects.count() == 1


@pytest.mark.django_db
def test_identical_payload_without_a_key_is_not_duplicated():
    service, campus, _ = create_catalogue_service()
    client = signed_in_client()

    first = client.post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )
    second = client.post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )

    assert first.status_code == 201, first.data
    assert second.status_code == 201, second.data
    assert second[REPLAY_HEADER] == "true"
    assert second.data["ticketNumber"] == first.data["ticketNumber"]
    assert ServiceRequest.objects.count() == 1


@pytest.mark.django_db
def test_identical_payload_outside_the_replay_window_creates_a_new_request():
    service, campus, _ = create_catalogue_service()
    client = signed_in_client()

    first = client.post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )

    assert first.status_code == 201, first.data

    client.post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )

    # Every earlier request now sits outside the window.
    with mock.patch("ismp.views.replay_window_seconds", return_value=0):
        third = client.post(
            SUBMIT_URL,
            submission_payload(service, campus),
            format="json",
        )

    assert third.status_code == 201, third.data
    assert REPLAY_HEADER not in third
    assert ServiceRequest.objects.count() == 2


@pytest.mark.django_db
def test_duplicate_request_failure_still_returns_the_original_request():
    service, campus, _ = create_catalogue_service()
    client = signed_in_client()

    first = client.post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
        headers={"Idempotency-Key": "race-0001"},
    )

    assert first.status_code == 201, first.data
    original = ServiceRequest.objects.get(ticketNumber=first.data["ticketNumber"])

    # Simulate a concurrent retry: the first lookup misses, and the insert
    # loses the race for the idempotency key.
    with mock.patch(
        "ismp.views._find_previous_submission",
        side_effect=[None, original],
    ), mock.patch.object(
        ServiceRequest.objects,
        "create",
        side_effect=IntegrityError("duplicate key value"),
    ):
        second = client.post(
            SUBMIT_URL,
            submission_payload(service, campus),
            format="json",
            headers={"Idempotency-Key": "race-0001"},
        )

    assert second.status_code == 201, second.data
    assert second.data["ticketNumber"] == first.data["ticketNumber"]
    assert ServiceRequest.objects.count() == 1


@pytest.mark.django_db
def test_database_failure_returns_a_retryable_error():
    service, campus, _ = create_catalogue_service()

    with mock.patch.object(
        ServiceRequest.objects,
        "create",
        side_effect=DatabaseError("connection lost"),
    ):
        response = signed_in_client().post(
            SUBMIT_URL,
            submission_payload(service, campus),
            format="json",
        )

    assert response.status_code == 503, response.data
    assert "detail" in response.data
    assert ServiceRequest.objects.count() == 0

@pytest.mark.django_db
def test_required_by_in_the_past_is_rejected():
    service, campus, _ = create_catalogue_service()

    payload = submission_payload(service, campus)
    payload["required_by"] = (
        timezone.now() - timedelta(days=1)
    ).isoformat()

    response = signed_in_client().post(SUBMIT_URL, payload, format="json")

    assert response.status_code == 400, response.data
    assert "required_by" in response.data
    assert ServiceRequest.objects.count() == 0


@pytest.mark.django_db
def test_required_by_in_the_future_is_saved():
    service, campus, _ = create_catalogue_service()

    payload = submission_payload(service, campus)
    payload["required_by"] = (
        timezone.now() + timedelta(days=5)
    ).isoformat()

    response = signed_in_client().post(SUBMIT_URL, payload, format="json")

    assert response.status_code == 201, response.data
    assert response.data["required_by"] is not None

def make_destination_campus(name="Routing destination campus"):
    return Campus.objects.create(name=name, location="Kampala")


@pytest.mark.django_db
def test_campus_rule_routes_service_request_to_destination_campus():
    service, source_campus, _ = create_catalogue_service()
    destination = make_destination_campus()
    RoutingRule.objects.create(
        ticket_type="SERVICE",
        campus=source_campus,
        destination_campus=destination,
    )

    response = signed_in_client().post(
        SUBMIT_URL,
        submission_payload(service, source_campus),
        format="json",
    )

    assert response.status_code in (200, 201)
    assert ServiceRequest.objects.get().campus_id == destination.id


@pytest.mark.django_db
def test_service_request_stays_in_source_campus_without_a_matching_rule():
    service, source_campus, _ = create_catalogue_service()
    destination = make_destination_campus()
    other_campus = make_destination_campus("Unrelated campus")
    RoutingRule.objects.create(
        ticket_type="SERVICE",
        campus=other_campus,
        destination_campus=destination,
    )

    response = signed_in_client().post(
        SUBMIT_URL,
        submission_payload(service, source_campus),
        format="json",
    )

    assert response.status_code in (200, 201)
    assert ServiceRequest.objects.get().campus_id == source_campus.id


@pytest.mark.django_db
def test_incident_rule_does_not_route_service_requests():
    service, source_campus, _ = create_catalogue_service()
    destination = make_destination_campus()
    RoutingRule.objects.create(
        ticket_type="INCIDENT",
        campus=source_campus,
        destination_campus=destination,
    )

    response = signed_in_client().post(
        SUBMIT_URL,
        submission_payload(service, source_campus),
        format="json",
    )

    assert response.status_code in (200, 201)
    assert ServiceRequest.objects.get().campus_id == source_campus.id


@pytest.mark.django_db
def test_inactive_rule_does_not_route_service_requests():
    service, source_campus, _ = create_catalogue_service()
    destination = make_destination_campus()
    RoutingRule.objects.create(
        ticket_type="SERVICE",
        campus=source_campus,
        destination_campus=destination,
        is_active=False,
    )

    response = signed_in_client().post(
        SUBMIT_URL,
        submission_payload(service, source_campus),
        format="json",
    )

    assert response.status_code in (200, 201)
    assert ServiceRequest.objects.get().campus_id == source_campus.id

@pytest.mark.django_db
def test_service_request_can_be_submitted_without_a_location():
    service, campus, _ = create_catalogue_service()

    payload = submission_payload(service, campus)
    payload.pop("service_location")

    response = signed_in_client().post(SUBMIT_URL, payload, format="json")

    assert response.status_code == 201, response.data
    assert ServiceRequest.objects.get().service_location == ""
