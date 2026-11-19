"""Queue summary: the kind filter counts incidents and service requests apart."""

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    department = Department.objects.create(name="Kind Dept")
    campus = Campus.objects.create(name="Kind Campus")
    category = Category.objects.create(department=department, name="Kind Cat")
    subcategory = Subcategory.objects.create(
        category=category, name="Kind Sub", priority="P2", sla="4 hours"
    )

    user = get_user_model().objects.create_user(
        username="kind-admin", password="test-password"
    )
    UserProfile.objects.create(user=user, role="Administrator")
    client = APIClient()
    client.force_authenticate(user)

    def make_incident(number, status="OPEN"):
        return Incident.objects.create(
            department=department,
            category=category,
            subcategory=subcategory,
            campus=campus,
            title=f"Incident {number}",
            location="Block A",
            description="x",
            priority="P2",
            sla="4 hours",
            status=status,
            ticket_number=f"INC-KIND-{number:04d}",
        )

    def make_request(number, status="SUBMITTED"):
        return ServiceRequest.objects.create(
            ticket_type="SERVICE",
            department=department,
            campus=campus,
            category="Kind Cat",
            description="x",
            reportedBy="Tester",
            title=f"Request {number}",
            status=status,
        )

    return {
        "client": client,
        "make_incident": make_incident,
        "make_request": make_request,
    }


def summary(world, **params):
    response = world["client"].get(reverse("campus-queue-summary"), params)
    assert response.status_code == 200
    return response.json()


def count_for(body, state):
    return next(row["count"] for row in body["states"] if row["state"] == state)


def seed(world):
    # Two open incidents and one in-progress one; one open service request.
    world["make_incident"](1)
    world["make_incident"](2)
    world["make_incident"](3, status="IN_PROGRESS")
    world["make_request"](1)


def test_without_kind_it_counts_both_kinds(world):
    seed(world)

    body = summary(world)

    assert body["total"] == 4


def test_kind_incident_counts_only_incidents(world):
    seed(world)

    body = summary(world, kind="incident")

    assert body["total"] == 3
    assert count_for(body, "OPEN") == 2
    assert count_for(body, "IN_PROGRESS") == 1


def test_kind_service_counts_only_service_requests(world):
    seed(world)

    body = summary(world, kind="service")

    assert body["total"] == 1
    assert count_for(body, "OPEN") == 1
    assert count_for(body, "IN_PROGRESS") == 0


def test_an_unknown_kind_is_refused(world):
    response = world["client"].get(
        reverse("campus-queue-summary"), {"kind": "everything"}
    )

    assert response.status_code == 400