import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from ismp.help_content import INFO_CONTENT
from ismp.models import Department, ServiceCategory


@pytest.fixture
def seeded_configuration():
    call_command("seed_initial_configuration")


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


@pytest.mark.django_db
def test_department_detail_returns_404_for_unknown_department():
    response = APIClient().get("/api/v1/departments/999999/")

    assert response.status_code == 404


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
