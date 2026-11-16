"""PATCH /profile/ must not let anyone grant or move their own queue access.

The campus department queue trusts the role, campus and department on a
UserProfile, and the profile endpoint lets users edit those same fields.
"""

import itertools

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from ismp.models import Campus, Department, UserProfile

pytestmark = pytest.mark.django_db

PROFILE_URL = "/api/v1/profile/"
QUEUE_ROLES = [
    "Campus Action Officer",
    "Department Supervisor",
    "Department Head",
    "Administrator",
]

_counter = itertools.count(1)


def make_scene():
    campus_a = Campus.objects.create(name="QT Profile Kibuli")
    campus_b = Campus.objects.create(name="QT Profile Entebbe")
    ict = Department.objects.create(name="QT Profile ICT")
    facilities = Department.objects.create(name="QT Profile Facilities")
    return campus_a, campus_b, ict, facilities


def make_client(role, campus=None, department=None):
    user = get_user_model().objects.create(username=f"qt-profile-{next(_counter)}")
    UserProfile.objects.update_or_create(
        user=user,
        defaults={"role": role, "campus": campus, "department": department},
    )
    client = APIClient()
    client.force_authenticate(user=user)
    return client, user


def patch(client, payload):
    return client.patch(PROFILE_URL, payload, format="json")


def stored(user):
    return UserProfile.objects.get(user=user)


# --- Nobody can grant themselves queue access -------------------------------


@pytest.mark.parametrize("role", QUEUE_ROLES)
def test_signed_in_user_cannot_grant_themselves_a_queue_role(role):
    campus, _, ict, _ = make_scene()
    client, user = make_client("Staff", campus, ict)

    response = patch(client, {"role": role})

    assert response.status_code == 403
    assert "role" in response.data
    assert stored(user).role == "Staff"


@pytest.mark.parametrize("role", QUEUE_ROLES)
def test_anonymous_request_cannot_grant_a_queue_role(role):
    make_scene()
    anonymous = APIClient()

    response = patch(anonymous, {"role": role})

    assert response.status_code in (401, 403)
    # Nobody is signed in, so there is no profile to read or to change.
    assert anonymous.get(PROFILE_URL).status_code in (401, 403)


def test_blocked_update_changes_nothing_at_all():
    campus, _, ict, _ = make_scene()
    client, user = make_client("Staff", campus, ict)

    response = patch(
        client,
        {"username": "renamed", "bio": "changed", "role": "Administrator"},
    )

    assert response.status_code == 403
    user.refresh_from_db()
    assert user.username != "renamed"
    assert stored(user).bio == ""
    assert stored(user).role == "Staff"


# --- Everything that worked before still works ------------------------------


def test_ordinary_role_can_still_be_chosen():
    campus, _, ict, _ = make_scene()
    client, user = make_client("Staff", campus, ict)

    response = patch(client, {"role": "Teacher"})

    assert response.status_code == 200
    assert stored(user).role == "Teacher"


def test_ordinary_user_can_still_change_campus_and_department():
    _, campus_b, _, facilities = make_scene()
    client, user = make_client("Staff")

    response = patch(client, {"campus": campus_b.pk, "department": facilities.pk})

    assert response.status_code == 200
    assert stored(user).campus_id == campus_b.pk
    assert stored(user).department_id == facilities.pk


# --- Queue-role holders cannot change their own scope -----------------------


@pytest.mark.parametrize("role", QUEUE_ROLES)
def test_queue_role_holder_cannot_change_their_own_role(role):
    campus, _, ict, _ = make_scene()
    client, user = make_client(role, campus, ict)

    response = patch(client, {"role": "Teacher"})

    assert response.status_code == 403
    assert "role" in response.data
    assert stored(user).role == role


def test_officer_cannot_move_to_another_campus():
    campus_a, campus_b, ict, _ = make_scene()
    client, user = make_client("Campus Action Officer", campus_a, ict)

    response = patch(client, {"campus": campus_b.pk})

    assert response.status_code == 403
    assert "campus" in response.data
    assert stored(user).campus_id == campus_a.pk


def test_officer_cannot_move_to_another_department():
    campus_a, _, ict, facilities = make_scene()
    client, user = make_client("Campus Action Officer", campus_a, ict)

    response = patch(client, {"department": facilities.pk})

    assert response.status_code == 403
    assert "department" in response.data
    assert stored(user).department_id == ict.pk


def test_officer_cannot_clear_their_campus_or_department():
    campus_a, _, ict, _ = make_scene()
    client, user = make_client("Campus Action Officer", campus_a, ict)

    assert patch(client, {"campus": None}).status_code == 403
    assert patch(client, {"department": None}).status_code == 403
    assert stored(user).campus_id == campus_a.pk
    assert stored(user).department_id == ict.pk


def test_officer_can_resubmit_unchanged_values_and_edit_other_fields():
    campus_a, _, ict, _ = make_scene()
    client, user = make_client("Campus Action Officer", campus_a, ict)

    response = patch(
        client,
        {
            "role": "Campus Action Officer",
            "campus": campus_a.pk,
            "department": ict.pk,
            "bio": "On site at Kibuli",
            "phone": "+256 700 000 000",
        },
    )

    assert response.status_code == 200
    profile = stored(user)
    assert profile.bio == "On site at Kibuli"
    assert profile.role == "Campus Action Officer"
    assert profile.campus_id == campus_a.pk