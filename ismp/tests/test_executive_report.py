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
