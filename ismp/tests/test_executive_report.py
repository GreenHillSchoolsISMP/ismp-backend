"""Tests for the executive report endpoint (DH-05)."""

import itertools

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import UserProfile

pytestmark = pytest.mark.django_db

_counter = itertools.count(1)


def make_user(role, with_profile=True):
    n = next(_counter)
    user = get_user_model().objects.create(username=f"er-user-{n}")
    if with_profile:
        UserProfile.objects.update_or_create(
            user=user, defaults={"role": role}
        )
    return user


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user=user)
    return client


def get_report(client, **params):
    return client.get(reverse("executive-report"), params)


# Access


def test_administrator_can_open_the_report():
    response = get_report(client_for(make_user("Administrator")))

    assert response.status_code == 200
    assert response.data["report"] == (
        "Consolidated Executive Performance Report"
    )
    assert "campuses" in response.data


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
def test_only_an_administrator_can_open_the_report(role):
    response = get_report(client_for(make_user(role)))

    assert response.status_code == 403


def test_user_without_a_profile_is_refused():
    response = get_report(client_for(make_user("Staff", with_profile=False)))

    assert response.status_code == 403


def test_unauthenticated_user_is_refused():
    response = get_report(client_for())

    assert response.status_code in (401, 403)


# Date range


def period_of(response):
    return response.data["period"]


def test_no_dates_means_an_open_period():
    response = get_report(client_for(make_user("Administrator")))

    assert response.status_code == 200
    assert period_of(response) == {"from": None, "to": None}


def test_a_valid_period_is_echoed_back():
    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-01-01", "to": "2026-03-31"},
    )

    assert response.status_code == 200
    assert period_of(response) == {"from": "2026-01-01", "to": "2026-03-31"}


@pytest.mark.parametrize(
    "key, value, expected",
    [
        ("from", "2026-01-01", {"from": "2026-01-01", "to": None}),
        ("to", "2026-03-31", {"from": None, "to": "2026-03-31"}),
    ],
)
def test_open_ended_periods_are_allowed(key, value, expected):
    response = get_report(
        client_for(make_user("Administrator")), **{key: value}
    )

    assert response.status_code == 200
    assert period_of(response) == expected


def test_empty_values_count_as_not_given():
    response = get_report(
        client_for(make_user("Administrator")), **{"from": "", "to": "   "}
    )

    assert response.status_code == 200
    assert period_of(response) == {"from": None, "to": None}


INVALID_DATES = [
    "2026-1-5",
    "01-01-2026",
    "yesterday",
    "2026/01/01",
    "2026-13-01",
    "2026-02-30",
]


@pytest.mark.parametrize("key", ["from", "to"])
@pytest.mark.parametrize("value", INVALID_DATES)
def test_invalid_dates_are_rejected(key, value):
    response = get_report(
        client_for(make_user("Administrator")), **{key: value}
    )

    assert response.status_code == 400
    assert key in response.data


def test_an_end_date_before_the_start_date_is_rejected():
    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-03-01", "to": "2026-01-01"},
    )

    assert response.status_code == 400
    assert "to" in response.data
    assert "from" not in response.data


def test_a_one_day_period_is_allowed():
    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-03-01", "to": "2026-03-01"},
    )

    assert response.status_code == 200
    assert period_of(response) == {"from": "2026-03-01", "to": "2026-03-01"}


def test_both_invalid_dates_are_reported_together():
    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "nope", "to": "also nope"},
    )

    assert response.status_code == 400
    assert "from" in response.data
    assert "to" in response.data


def test_a_non_administrator_gets_403_before_any_date_checking():
    response = get_report(
        client_for(make_user("Staff")), **{"from": "nope"}
    )

    assert response.status_code == 403


# Campus list


def make_campus(name, location=""):
    from ismp.models import Campus

    return Campus.objects.create(name=name, location=location)


def campuses_of(response):
    return response.data["campuses"]


@pytest.mark.django_db
def test_no_campuses_gives_an_empty_list():
    response = get_report(client_for(make_user("Administrator")))

    assert response.status_code == 200
    assert campuses_of(response) == []


@pytest.mark.django_db
def test_a_campus_without_tickets_still_appears():
    campus = make_campus("North Campus", "Kampala")

    response = get_report(client_for(make_user("Administrator")))

    assert response.status_code == 200
    assert campuses_of(response) == [
        {"id": campus.id, "name": "North Campus", "location": "Kampala"}
    ]


@pytest.mark.django_db
def test_campuses_are_ordered_by_name():
    make_campus("Zebra Campus")
    make_campus("Alpha Campus")
    make_campus("Middle Campus")

    response = get_report(client_for(make_user("Administrator")))

    names = [block["name"] for block in campuses_of(response)]
    assert names == ["Alpha Campus", "Middle Campus", "Zebra Campus"]


@pytest.mark.django_db
def test_the_date_range_does_not_hide_campuses():
    make_campus("North Campus")

    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-01-01", "to": "2026-01-31"},
    )

    assert response.status_code == 200
    assert len(campuses_of(response)) == 1
