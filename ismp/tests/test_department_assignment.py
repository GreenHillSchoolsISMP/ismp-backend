import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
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


def create_scoped_user(username, role, campus, department, *, is_staff=False):
    user = get_user_model().objects.create_user(
        username=username,
        is_staff=is_staff,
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
