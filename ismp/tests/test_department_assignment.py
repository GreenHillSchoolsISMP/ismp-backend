import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APIClient

from ismp.models import Campus, Department, UserProfile


@pytest.fixture
def department_scope(db):
    department = Department.objects.create(name="Assignment API Facilities")
    other_department = Department.objects.create(
        name="Assignment API ICT"
    )
    campus = Campus.objects.create(name="Assignment API Campus")
    return department, other_department, campus


def create_scoped_user(
    username,
    role,
    campus,
    department,
    *,
    is_staff=False,
    is_superuser=False,
):
    user = get_user_model().objects.create_user(
        username=username,
        is_staff=is_staff,
        is_superuser=is_superuser,
    )
    UserProfile.objects.create(
        user=user,
        role=role,
        campus=campus,
        department=department,
    )
    return user


def assignment_method_url(department):
    return f"/api/v1/departments/{department.pk}/assignment-method/"


@pytest.mark.django_db
def test_administrator_can_view_and_configure_any_department(department_scope):
    department, other_department, campus = department_scope
    administrator = create_scoped_user(
        "assignment-api-admin",
        "Administrator",
        campus,
        department,
    )
    client = APIClient()
    client.force_authenticate(administrator)

    response = client.patch(
        assignment_method_url(other_department),
        {"assignment_method": "ROUND_ROBIN"},
        format="json",
    )

    assert response.status_code == 200
    assert response.json()["assignment_method"] == "ROUND_ROBIN"
    other_department.refresh_from_db()
    assert other_department.assignment_method == "ROUND_ROBIN"

    response = client.get(assignment_method_url(other_department))
    assert response.status_code == 200
    assert response.json()["department_id"] == other_department.pk
    assert department.assignment_method == "LEAST_LOADED"


@pytest.mark.django_db
def test_generic_department_update_preserves_assignment_method(department_scope):
    department, _other_department, campus = department_scope
    department.assignment_method = "ROUND_ROBIN"
    department.save(update_fields=["assignment_method"])
    administrator = create_scoped_user(
        "assignment-api-generic-update-admin",
        "Administrator",
        campus,
        department,
        is_staff=True,
    )
    client = APIClient()
    client.force_authenticate(administrator)

    response = client.patch(
        f"/api/v1/departments/{department.pk}/",
        {
            "description": "Updated department description",
            "assignment_method": "LEAST_LOADED",
        },
        format="json",
    )

    assert response.status_code == 200
    department.refresh_from_db()
    assert department.description == "Updated department description"
    assert department.assignment_method == "ROUND_ROBIN"


@pytest.mark.django_db
def test_department_admin_exposes_assignment_method():
    department_admin = admin.site._registry[Department]

    assert "assignment_method" in department_admin.list_display
    assert "assignment_method" in department_admin.get_fields(None)


@pytest.mark.django_db
def test_department_supervisor_can_configure_only_their_department(
    department_scope,
):
    department, other_department, campus = department_scope
    supervisor = create_scoped_user(
        "assignment-api-supervisor",
        "Department Supervisor",
        campus,
        department,
    )
    client = APIClient()
    client.force_authenticate(supervisor)

    response = client.get(assignment_method_url(department))
    assert response.status_code == 200
    assert response.json()["assignment_method"] == "LEAST_LOADED"

    response = client.patch(
        assignment_method_url(department),
        {"assignment_method": "ROUND_ROBIN"},
        format="json",
    )
    assert response.status_code == 200
    department.refresh_from_db()
    assert department.assignment_method == "ROUND_ROBIN"

    response = client.patch(
        assignment_method_url(other_department),
        {"assignment_method": "LEAST_LOADED"},
        format="json",
    )
    assert response.status_code == 403
    other_department.refresh_from_db()
    assert other_department.assignment_method == "LEAST_LOADED"


@pytest.mark.django_db
def test_supervisor_cannot_change_department_through_payload(
    department_scope,
):
    department, other_department, campus = department_scope
    supervisor = create_scoped_user(
        "assignment-api-payload-supervisor",
        "Department Supervisor",
        campus,
        department,
    )
    client = APIClient()
    client.force_authenticate(supervisor)

    response = client.patch(
        assignment_method_url(department),
        {
            "assignment_method": "ROUND_ROBIN",
            "department_id": other_department.pk,
        },
        format="json",
    )

    assert response.status_code == 200
    department.refresh_from_db()
    other_department.refresh_from_db()
    assert department.assignment_method == "ROUND_ROBIN"
    assert other_department.assignment_method == "LEAST_LOADED"


@pytest.mark.django_db
def test_other_roles_and_unscoped_supervisors_cannot_configure_method(
    department_scope,
):
    department, _other_department, campus = department_scope
    officer = create_scoped_user(
        "assignment-api-officer",
        "Campus Action Officer",
        campus,
        department,
    )
    no_campus = create_scoped_user(
        "assignment-api-unscoped-supervisor",
        "Department Supervisor",
        None,
        department,
    )
    client = APIClient()

    for user in (officer, no_campus):
        client.force_authenticate(user)
        response = client.patch(
            assignment_method_url(department),
            {"assignment_method": "ROUND_ROBIN"},
            format="json",
        )
        assert response.status_code == 403

    client.force_authenticate(None)
    response = client.patch(
        assignment_method_url(department),
        {"assignment_method": "ROUND_ROBIN"},
        format="json",
    )
    assert response.status_code in (401, 403)
    department.refresh_from_db()
    assert department.assignment_method == "LEAST_LOADED"


@pytest.mark.django_db
def test_invalid_assignment_method_is_rejected(department_scope):
    department, _other_department, campus = department_scope
    administrator = create_scoped_user(
        "assignment-api-invalid-admin",
        "Administrator",
        campus,
        department,
    )
    client = APIClient()
    client.force_authenticate(administrator)

    response = client.patch(
        assignment_method_url(department),
        {"assignment_method": "RANDOM"},
        format="json",
    )

    assert response.status_code == 400
    department.refresh_from_db()
    assert department.assignment_method == "LEAST_LOADED"


def signed_in(user):
    """Authenticate a request the way GreenHill Auth does while enforced."""

    client = APIClient()
    client.force_authenticate(user=user, token="test-access-token")
    return client


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_administrator_role_configures_any_department(
    department_scope,
):
    department, other_department, campus = department_scope
    administrator = create_scoped_user(
        "assignment-api-enforced-admin",
        "Administrator",
        campus,
        department,
    )
    client = signed_in(administrator)

    response = client.patch(
        assignment_method_url(other_department),
        {"assignment_method": "ROUND_ROBIN"},
        format="json",
    )

    assert response.status_code == 200
    other_department.refresh_from_db()
    assert other_department.assignment_method == "ROUND_ROBIN"

    response = client.get(assignment_method_url(department))
    assert response.status_code == 200


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_supervisor_and_head_are_limited_to_their_department(
    department_scope,
):
    department, other_department, campus = department_scope
    supervisor = create_scoped_user(
        "assignment-api-enforced-supervisor",
        "Department Supervisor",
        campus,
        department,
    )
    head = create_scoped_user(
        "assignment-api-enforced-head",
        "Department Head",
        campus,
        department,
    )

    for user in (supervisor, head):
        client = signed_in(user)
        own = client.patch(
            assignment_method_url(department),
            {"assignment_method": "ROUND_ROBIN"},
            format="json",
        )
        assert own.status_code == 200, user.username

        other = client.patch(
            assignment_method_url(other_department),
            {"assignment_method": "LEAST_LOADED"},
            format="json",
        )
        assert other.status_code == 403, user.username

    other_department.refresh_from_db()
    assert other_department.assignment_method == "LEAST_LOADED"


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_head_without_a_department_is_refused(department_scope):
    department, _other_department, campus = department_scope
    head = create_scoped_user(
        "assignment-api-enforced-headless",
        "Department Head",
        campus,
        None,
    )
    client = signed_in(head)

    response = client.patch(
        assignment_method_url(department),
        {"assignment_method": "ROUND_ROBIN"},
        format="json",
    )

    assert response.status_code == 403
    department.refresh_from_db()
    assert department.assignment_method == "LEAST_LOADED"


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_django_flags_alone_cannot_configure_assignment(
    department_scope,
):
    department, _other_department, campus = department_scope
    flag_holders = [
        create_scoped_user(
            f"assignment-api-flags-{number}",
            "Staff",
            campus,
            department,
            is_staff=True,
            is_superuser=is_superuser,
        )
        for number, is_superuser in enumerate((False, True))
    ]

    for user in flag_holders:
        client = signed_in(user)
        response = client.patch(
            assignment_method_url(department),
            {"assignment_method": "ROUND_ROBIN"},
            format="json",
        )
        assert response.status_code == 403, user.username

    department.refresh_from_db()
    assert department.assignment_method == "LEAST_LOADED"


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_other_roles_are_refused(department_scope):
    department, _other_department, campus = department_scope
    roles = (
        "Staff",
        "Teacher",
        "Student",
        "Parent",
        "Campus Action Officer",
    )

    for number, role in enumerate(roles):
        user = create_scoped_user(
            f"assignment-api-role-{number}",
            role,
            campus,
            department,
        )
        response = signed_in(user).patch(
            assignment_method_url(department),
            {"assignment_method": "ROUND_ROBIN"},
            format="json",
        )
        assert response.status_code == 403, role

    department.refresh_from_db()
    assert department.assignment_method == "LEAST_LOADED"


@override_settings(ISMP_AUTH_ENFORCED=True)
@pytest.mark.django_db
def test_enforced_request_without_a_token_is_refused(department_scope):
    department, _other_department, campus = department_scope
    administrator = create_scoped_user(
        "assignment-api-enforced-no-token",
        "Administrator",
        campus,
        department,
    )
    client = APIClient()
    client.force_authenticate(administrator)

    response = client.patch(
        assignment_method_url(department),
        {"assignment_method": "ROUND_ROBIN"},
        format="json",
    )

    assert response.status_code == 403


@override_settings(ISMP_AUTH_ENFORCED=False)
@pytest.mark.django_db
def test_without_enforcement_django_staff_still_configures_assignment(
    department_scope,
):
    department, _other_department, campus = department_scope
    staffer = create_scoped_user(
        "assignment-api-local-staff",
        "Staff",
        campus,
        department,
        is_staff=True,
    )
    client = APIClient()
    client.force_authenticate(staffer)

    response = client.patch(
        assignment_method_url(department),
        {"assignment_method": "ROUND_ROBIN"},
        format="json",
    )

    assert response.status_code == 200
