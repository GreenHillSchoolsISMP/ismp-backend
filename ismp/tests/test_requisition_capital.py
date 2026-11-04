"""Tests for marking purchase requisitions as capital (DH-04)."""

import itertools
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    PurchaseRequisition,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db

_counter = itertools.count(1)


def make_user(role, campus=None, department=None):
    n = next(_counter)
    user = get_user_model().objects.create(username=f"cap-user-{n}")
    UserProfile.objects.update_or_create(
        user=user,
        defaults={"role": role, "campus": campus, "department": department},
    )
    return user


@pytest.fixture
def world():
    n = next(_counter)
    department = Department.objects.create(name=f"CAP Facilities {n}")
    campus = Campus.objects.create(name=f"CAP Kibuli {n}")
    category = Category.objects.create(
        department=department, name=f"CAP category {n}"
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name=f"CAP subcategory {n}",
        priority="P3",
        sla="24 hours",
    )
    return SimpleNamespace(
        department=department,
        campus=campus,
        category=category,
        subcategory=subcategory,
        requester=make_user("Staff"),
        officer=make_user("Campus Action Officer", campus, department),
    )


def make_incident(world):
    n = next(_counter)
    return Incident.objects.create(
        requester=world.requester,
        campus=world.campus,
        department=world.department,
        category=world.category,
        subcategory=world.subcategory,
        title=f"Broken generator {n}",
        location="Main block",
        description="The generator will not start",
        priority="P3",
        sla="24 hours",
        ticket_number=f"CAP-INC-{n}",
        status="OPEN",
    )


def requisitions_url(incident):
    return reverse(
        "technician-ticket-requisitions", args=[incident.ticket_number]
    )


def officer_client(world):
    client = APIClient()
    client.force_authenticate(user=world.officer)
    return client


def raise_requisition(world, cost, **extra):
    incident = make_incident(world)
    payload = {
        "item": "Generator",
        "quantity": 1,
        "estimated_cost": cost,
        "justification": "Needed urgently",
        "hold_reason": "The required item is out of stock.",
    }
    payload.update(extra)
    response = officer_client(world).post(
        requisitions_url(incident), payload, format="json"
    )
    return incident, response


@pytest.mark.parametrize(
    "cost, expected",
    [
        ("4999999.99", False),
        ("5000000.00", True),
        ("7500000.50", True),
    ],
)
def test_a_requisition_is_capital_from_the_threshold_upwards(
    world, settings, cost, expected
):
    settings.CAPITAL_PROCUREMENT_THRESHOLD = "5000000"

    _, response = raise_requisition(world, cost)

    assert response.status_code == 201
    assert response.data["is_capital"] is expected


def test_without_a_threshold_nothing_is_capital(world, settings):
    settings.CAPITAL_PROCUREMENT_THRESHOLD = None

    _, response = raise_requisition(world, "99999999.00")

    assert response.status_code == 201
    assert response.data["is_capital"] is False


def test_the_client_cannot_set_the_capital_flag(world, settings):
    settings.CAPITAL_PROCUREMENT_THRESHOLD = "5000000"

    _, response = raise_requisition(world, "10.00", is_capital=True)

    assert response.status_code == 201
    assert response.data["is_capital"] is False
    assert PurchaseRequisition.objects.get().is_capital is False


def test_the_capital_flag_is_saved(world, settings):
    settings.CAPITAL_PROCUREMENT_THRESHOLD = "5000000"

    _, response = raise_requisition(world, "6000000.00")

    assert response.status_code == 201
    saved = PurchaseRequisition.objects.get()
    assert saved.is_capital is True
    assert saved.status == PurchaseRequisition.STATUS_PENDING


def test_the_requisition_list_shows_the_capital_flag(world, settings):
    settings.CAPITAL_PROCUREMENT_THRESHOLD = "5000000"
    incident, created = raise_requisition(world, "6000000.00")
    assert created.status_code == 201

    response = officer_client(world).get(requisitions_url(incident))

    assert response.status_code == 200
    assert [item["is_capital"] for item in response.data] == [True]
