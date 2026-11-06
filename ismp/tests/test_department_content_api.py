import pytest
from django.contrib import admin
from django.core.management import call_command
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.help_content import INFO_CONTENT
from ismp.models import Category, Department, ServiceCategory


@pytest.fixture
def seeded_configuration():
    call_command("seed_initial_configuration")


@pytest.fixture
def admin_client(db):
    admin = User.objects.create_user(
        username="department-admin",
        is_staff=True,
    )
    client = APIClient()
    client.force_authenticate(user=admin)
    return client


@pytest.mark.django_db
def test_departments_endpoint_returns_presentation_content(
    seeded_configuration,
):
    response = APIClient().get("/api/v1/departments/")

    assert response.status_code == 200

    departments = {item["name"]: item for item in response.json()}

    ict = departments["ICT"]
    assert ict["short_name"] == "ICT"
    assert ict["tagline"] == "Devices, network and classroom technology"
    assert "ICT team" in ict["about"]
    assert ict["allow_anonymous"] is False

    # Every seeded department carries its presentation content.
    for department in departments.values():
        assert department["short_name"].strip()
        assert department["tagline"].strip()
        assert department["about"].strip()


@pytest.mark.django_db
def test_every_seeded_department_has_content(seeded_configuration):
    for department in Department.objects.all():
        assert department.short_name, department.name
        assert department.tagline, department.name
        assert department.about, department.name


@pytest.mark.django_db
def test_department_detail_returns_a_single_department(seeded_configuration):
    ict = Department.objects.get(name="ICT")

    response = APIClient().get(f"/api/v1/departments/{ict.id}/")

    assert response.status_code == 200

    data = response.json()
    assert data["id"] == ict.id
    assert data["name"] == "ICT"
    assert data["short_name"] == "ICT"
    assert data["allow_anonymous"] is False


@pytest.mark.django_db
def test_department_anonymous_setting_is_read_only(admin_client):
    department = Department.objects.create(name="Read-only anonymous setting")

    response = admin_client.patch(
        f"/api/v1/departments/{department.pk}/",
        {"allow_anonymous": True},
        format="json",
    )

    assert response.status_code == 200
    department.refresh_from_db()
    assert department.allow_anonymous is False


@pytest.mark.django_db
def test_department_anonymous_setting_is_editable_in_admin():
    assert "allow_anonymous" in admin.site._registry[Department].list_editable


@pytest.mark.django_db
def test_department_detail_returns_404_for_unknown_department():
    response = APIClient().get("/api/v1/departments/999999/")

    assert response.status_code == 404


@pytest.mark.django_db
def test_create_department(admin_client):
    payload = {
        "name": "Human Resources",
        "short_name": "HR",
        "tagline": "People and culture",
        "description": "Staff support",
        "about": "The HR department supports staff.",
    }

    response = admin_client.post(
        "/api/v1/departments/",
        payload,
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["name"] == payload["name"]
    assert response.json()["short_name"] == payload["short_name"]
    assert response.json()["tagline"] == payload["tagline"]
    assert response.json()["description"] == payload["description"]
    assert response.json()["about"] == payload["about"]
    assert Department.objects.filter(name=payload["name"]).exists()


@pytest.mark.django_db
def test_create_department_rejects_duplicate_name(admin_client):
    Department.objects.create(name="Human Resources")

    response = admin_client.post(
        "/api/v1/departments/",
        {"name": "Human Resources"},
        format="json",
    )

    assert response.status_code == 400
    assert "name" in response.json()


@pytest.mark.django_db
def test_create_department_requires_staff_access():
    response = APIClient().post(
        "/api/v1/departments/",
        {"name": "Human Resources"},
        format="json",
    )

    assert response.status_code in (401, 403)
    assert not Department.objects.filter(name="Human Resources").exists()


@pytest.mark.django_db
def test_update_department_with_put(admin_client):
    department = Department.objects.create(
        name="Human Resources",
        short_name="HR",
        tagline="Old tagline",
        description="Old description",
        about="Old about text",
    )
    payload = {
        "name": "People and Culture",
        "short_name": "People",
        "tagline": "New tagline",
        "description": "New description",
        "about": "New about text",
    }

    response = admin_client.put(
        f"/api/v1/departments/{department.pk}/",
        payload,
        format="json",
    )

    assert response.status_code == 200
    department.refresh_from_db()
    assert department.name == payload["name"]
    assert department.short_name == payload["short_name"]
    assert department.tagline == payload["tagline"]
    assert department.description == payload["description"]
    assert department.about == payload["about"]


@pytest.mark.django_db
def test_update_department_with_patch_preserves_unmodified_fields(admin_client):
    department = Department.objects.create(
        name="Human Resources",
        short_name="HR",
        tagline="People and culture",
        description="Staff support",
        about="HR department",
    )

    response = admin_client.patch(
        f"/api/v1/departments/{department.pk}/",
        {"tagline": "Supporting our people"},
        format="json",
    )

    assert response.status_code == 200
    department.refresh_from_db()
    assert department.tagline == "Supporting our people"
    assert department.name == "Human Resources"
    assert department.short_name == "HR"
    assert department.description == "Staff support"


@pytest.mark.django_db
def test_delete_department(admin_client):
    department = Department.objects.create(name="Human Resources")

    response = admin_client.delete(
        f"/api/v1/departments/{department.pk}/",
    )

    assert response.status_code == 204
    assert not Department.objects.filter(pk=department.pk).exists()


@pytest.mark.django_db
def test_delete_department_in_use_returns_conflict(admin_client):
    department = Department.objects.create(name="Human Resources")
    Category.objects.create(name="Staff Support", department=department)

    response = admin_client.delete(
        f"/api/v1/departments/{department.pk}/",
    )

    assert response.status_code == 409
    assert Department.objects.filter(pk=department.pk).exists()


@pytest.mark.django_db
def test_department_mutations_return_not_found_for_unknown_id(admin_client):
    path = "/api/v1/departments/999999/"

    assert admin_client.put(path, {"name": "Missing"}).status_code == 404
    assert admin_client.patch(path, {"name": "Missing"}).status_code == 404
    assert admin_client.delete(path).status_code == 404


@pytest.mark.django_db
def test_service_categories_endpoint_lists_categories():
    ServiceCategory.objects.create(
        name="Hardware & Equipment",
        description="Devices and peripherals",
    )
    ServiceCategory.objects.create(
        name="Software & Licensing",
        description="Applications and licenses",
    )

    response = APIClient().get("/api/v1/service-categories/")

    assert response.status_code == 200

    data = response.json()
    assert {item["name"] for item in data} == {
        "Hardware & Equipment",
        "Software & Licensing",
    }
    assert {item["description"] for item in data} == {
        "Devices and peripherals",
        "Applications and licenses",
    }


@pytest.mark.django_db
def test_service_categories_can_be_searched_by_name():
    ServiceCategory.objects.create(name="Hardware & Equipment")
    ServiceCategory.objects.create(name="Software & Licensing")

    response = APIClient().get(
        "/api/v1/service-categories/",
        {"search": "software"},
    )

    assert response.status_code == 200

    data = response.json()
    assert len(data) == 1
    assert data[0]["name"] == "Software & Licensing"


@pytest.mark.django_db
def test_help_content_index_returns_every_entry():
    response = APIClient().get("/api/v1/help/")

    assert response.status_code == 200

    data = response.json()
    assert set(data.keys()) == set(INFO_CONTENT.keys())

    for key in INFO_CONTENT:
        assert "title" in data[key]
        assert "text" in data[key]
        assert "sections" in data[key]


@pytest.mark.django_db
def test_help_key_endpoint_still_works_alongside_the_index():
    response = APIClient().get("/api/v1/help/report-incident/")

    assert response.status_code == 200
    assert response.json()["title"] == "Report an Incident"
