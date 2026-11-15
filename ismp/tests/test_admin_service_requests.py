"""Administrators see every service request; everyone else only their own."""

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import Campus, Department, ServiceRequest, UserProfile

pytestmark = pytest.mark.django_db


def make_user(username, role=None):
    user = get_user_model().objects.create_user(
        username=username, password="test-password"
    )
    if role:
        UserProfile.objects.create(user=user, role=role)
    return user


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def make_service_request(requester, number):
    return ServiceRequest.objects.create(
        ticketNumber=number,
        ticket_type="SERVICE",
        requester=requester,
        department=Department.objects.get_or_create(name="Admin Svc Dept")[0],
        campus=Campus.objects.get_or_create(name="Admin Svc Campus")[0],
        category="Transport",
        title="Book a bus",
        service_location="Main reception",
        description="Please book a bus for the school trip.",
        urgency="HIGH",
        status="SUBMITTED",
        reportedBy=requester.username,
    )


def listed_numbers(response):
    assert response.status_code == 200
    data = response.json()
    rows = data["results"] if isinstance(data, dict) else data
    return {row.get("ticketNumber") or row.get("ticket_number") for row in rows}


@pytest.fixture
def people():
    owner = make_user("svc-owner", "Staff")
    other = make_user("svc-other", "Staff")
    admin = make_user("svc-admin", "Administrator")
    make_service_request(owner, "REQ-ADMIN-0001")
    return {"owner": owner, "other": other, "admin": admin}


def test_an_administrator_sees_every_service_request(people):
    response = client_for(people["admin"]).get(reverse("service-request-history") + "?scope=all")

    assert "REQ-ADMIN-0001" in listed_numbers(response)


def test_the_owner_still_sees_their_own_service_request(people):
    response = client_for(people["owner"]).get(reverse("service-request-history"))

    assert "REQ-ADMIN-0001" in listed_numbers(response)


def test_someone_else_still_does_not_see_it(people):
    response = client_for(people["other"]).get(reverse("service-request-history"))

    assert "REQ-ADMIN-0001" not in listed_numbers(response)


def test_an_administrator_does_not_see_a_deleted_service_request(people):
    ServiceRequest.objects.filter(ticketNumber="REQ-ADMIN-0001").update(
        deleted_at=timezone.now()
    )

    response = client_for(people["admin"]).get(reverse("service-request-history") + "?scope=all")

    assert "REQ-ADMIN-0001" not in listed_numbers(response)

def test_an_administrator_without_scope_sees_only_their_own(people):
    response = client_for(people["admin"]).get(reverse("service-request-history"))

    assert "REQ-ADMIN-0001" not in listed_numbers(response)


def test_asking_for_scope_all_does_not_help_a_non_administrator(people):
    response = client_for(people["other"]).get(
        reverse("service-request-history") + "?scope=all"
    )

    assert "REQ-ADMIN-0001" not in listed_numbers(response)

def test_an_administrator_can_open_anyones_service_request(people):
    response = client_for(people["admin"]).get(
        reverse(
            "service-request-history-details",
            kwargs={"ticket_number": "REQ-ADMIN-0001"},
        )
    )

    assert response.status_code == 200


def test_the_owner_can_open_their_service_request(people):
    response = client_for(people["owner"]).get(
        reverse(
            "service-request-history-details",
            kwargs={"ticket_number": "REQ-ADMIN-0001"},
        )
    )

    assert response.status_code == 200


def test_someone_else_cannot_open_it(people):
    response = client_for(people["other"]).get(
        reverse(
            "service-request-history-details",
            kwargs={"ticket_number": "REQ-ADMIN-0001"},
        )
    )

    assert response.status_code == 404