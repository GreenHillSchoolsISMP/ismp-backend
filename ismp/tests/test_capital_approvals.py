"""Tests for the Level 4 list of capital procurement requests (DH-04)."""

import itertools
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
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


def make_user(role, campus=None, department=None, with_profile=True):
    n = next(_counter)
    user = get_user_model().objects.create(username=f"cl-user-{n}")
    if with_profile:
        UserProfile.objects.update_or_create(
            user=user,
            defaults={
                "role": role,
                "campus": campus,
                "department": department,
            },
        )
    return user


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user=user)
    return client


@pytest.fixture
def world():
    n = next(_counter)
    department = Department.objects.create(name=f"CL Facilities {n}")
    campus_a = Campus.objects.create(name=f"CL Kibuli {n}")
    campus_b = Campus.objects.create(name=f"CL Entebbe {n}")
    category = Category.objects.create(
        department=department, name=f"CL category {n}"
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name=f"CL subcategory {n}",
        priority="P3",
        sla="24 hours",
    )
    return SimpleNamespace(
        department=department,
        campus_a=campus_a,
        campus_b=campus_b,
        category=category,
        subcategory=subcategory,
        admin=make_user("Administrator"),
        requester=make_user("Staff", campus_a, department),
    )


def make_incident(world, campus):
    n = next(_counter)
    return Incident.objects.create(
        requester=world.requester,
        campus=campus,
        department=world.department,
        category=world.category,
        subcategory=world.subcategory,
        title=f"Broken generator {n}",
        location="Main block",
        description="The generator will not start",
        priority="P3",
        sla="24 hours",
        ticket_number=f"CL-INC-{n}",
        status="OPEN",
    )


def make_requisition(world, campus=None, **overrides):
    campus = campus or world.campus_a
    fields = {
        "incident": make_incident(world, campus),
        "campus": campus,
        "department": world.department,
        "requested_by": world.requester,
        "item": "Generator",
        "quantity": 1,
        "estimated_cost": "6000000.00",
        "justification": "Needed urgently",
        "status": PurchaseRequisition.STATUS_PENDING,
        "is_capital": True,
    }
    fields.update(overrides)
    return PurchaseRequisition.objects.create(**fields)


def get_list(client, **params):
    return client.get(reverse("capital-requisition-list"), params)


def ids(response):
    return [item["id"] for item in response.data["results"]]


# Access


@pytest.mark.parametrize(
    "role",
    [
        "Staff",
        "Teacher",
        "Student",
        "Parent",
        "Campus Action Officer",
        "Department Supervisor",
        "Department Head",
    ],
)
def test_only_an_administrator_can_open_the_list(world, role):
    user = make_user(role, world.campus_a, world.department)
    make_requisition(world)

    assert get_list(client_for(user)).status_code == 403


def test_user_without_a_profile_is_refused(world):
    user = make_user("Staff", with_profile=False)

    assert get_list(client_for(user)).status_code == 403


def test_unauthenticated_user_is_refused(world):
    assert get_list(client_for()).status_code in (401, 403)


# What is listed


def test_administrator_sees_capital_requests_from_all_campuses(world):
    first = make_requisition(world, world.campus_a)
    second = make_requisition(world, world.campus_b)

    response = get_list(client_for(world.admin))

    assert response.status_code == 200
    assert response.data["count"] == 2
    assert set(ids(response)) == {first.pk, second.pk}


def test_requests_below_the_threshold_are_not_listed(world):
    capital = make_requisition(world)
    make_requisition(world, is_capital=False, estimated_cost="100.00")

    response = get_list(client_for(world.admin))

    assert ids(response) == [capital.pk]


def test_by_default_only_undecided_requests_are_listed(world):
    pending = make_requisition(world)
    executive = make_requisition(
        world, status=PurchaseRequisition.STATUS_PENDING_EXECUTIVE
    )
    make_requisition(world, status=PurchaseRequisition.STATUS_APPROVED)
    make_requisition(world, status=PurchaseRequisition.STATUS_REJECTED)

    response = get_list(client_for(world.admin))

    assert set(ids(response)) == {pending.pk, executive.pk}


def test_the_status_filter_shows_everything_or_chosen_statuses(world):
    make_requisition(world)
    approved = make_requisition(
        world, status=PurchaseRequisition.STATUS_APPROVED
    )
    rejected = make_requisition(
        world, status=PurchaseRequisition.STATUS_REJECTED
    )
    client = client_for(world.admin)

    assert get_list(client, status="all").data["count"] == 3
    assert ids(get_list(client, status="APPROVED")) == [approved.pk]
    assert set(ids(get_list(client, status="APPROVED,REJECTED"))) == {
        approved.pk,
        rejected.pk,
    }


def test_the_campus_filter_limits_the_list(world):
    make_requisition(world, world.campus_a)
    other = make_requisition(world, world.campus_b)

    response = get_list(client_for(world.admin), campus=world.campus_b.pk)

    assert ids(response) == [other.pk]


def test_the_oldest_requests_come_first(world):
    newest = make_requisition(world)
    oldest = make_requisition(world)
    middle = make_requisition(world)
    now = timezone.now()
    for requisition, days in ((oldest, 3), (middle, 2), (newest, 1)):
        PurchaseRequisition.objects.filter(pk=requisition.pk).update(
            created_at=now - timedelta(days=days)
        )

    response = get_list(client_for(world.admin))

    assert ids(response) == [oldest.pk, middle.pk, newest.pk]


@pytest.mark.parametrize(
    "params",
    [
        {"status": "NOPE"},
        {"status": "APPROVED,NOPE"},
        {"campus": "abc"},
        {"campus": "-1"},
    ],
)
def test_invalid_filters_are_rejected(world, params):
    response = get_list(client_for(world.admin), **params)

    assert response.status_code == 400
    assert set(response.data) & {"status", "campus"}


def test_each_request_shows_what_a_reviewer_needs(world):
    requisition = make_requisition(world)

    response = get_list(client_for(world.admin))

    item = response.data["results"][0]
    assert item["ticket_number"] == requisition.incident.ticket_number
    assert item["ticket_title"] == requisition.incident.title
    assert item["campus_name"] == world.campus_a.name
    assert item["department_name"] == world.department.name
    assert item["item"] == "Generator"
    assert str(item["estimated_cost"]) == "6000000.00"
    assert item["status"] == PurchaseRequisition.STATUS_PENDING
    assert item["status_label"] == "Pending Approval"
    assert item["requested_by_name"] == world.requester.username
