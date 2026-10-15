
import pytest
from rest_framework.test import APIClient

from ismp.models import Department, ServiceCategory, Service


@pytest.fixture
def service_catalogue_data(db):
    department = Department.objects.create(
        name="ICT Services",
        description="Information and communication technology services",
    )

    category = ServiceCategory.objects.create(
        name="Hardware Support",
        description="Hardware-related services",
    )

    Service.objects.create(
        name="New staff hardware provisioning",
        description="Request hardware for a new staff member.",
        category=category,
        department=department,
        approval_person="Line Manager / Head of Department",
        fulfilment_target="2-5 business days",
        requirements="Provide the staff member's details.",
        eligibility="School staff",
    )

    Service.objects.create(
        name="Software license installation",
        description="Request software installation or a license.",
        category=category,
        department=department,
        approval_person="Line Manager / Head of Department",
        fulfilment_target="2-5 business days",
        requirements="Specify the required software.",
        eligibility="School staff",
    )

    return department, category


@pytest.mark.django_db
def test_get_services_returns_catalogue_services(service_catalogue_data):
    response = APIClient().get("/api/v1/services/")

    assert response.status_code == 200
    assert len(response.data) == 2
    assert {
        item["name"] for item in response.data
    } == {
        "New staff hardware provisioning",
        "Software license installation",
    }


@pytest.mark.django_db
def test_search_services_by_name(service_catalogue_data):
    response = APIClient().get(
        "/api/v1/services/",
        {"search": "hardware"},
    )

    assert response.status_code == 200
    assert len(response.data) == 1
    assert response.data[0]["name"] == "New staff hardware provisioning"


@pytest.mark.django_db
def test_search_services_by_description(service_catalogue_data):
    response = APIClient().get(
        "/api/v1/services/",
        {"search": "software installation"},
    )

    assert response.status_code == 200
    assert len(response.data) == 1
    assert response.data[0]["name"] == "Software license installation"


@pytest.mark.django_db
def test_search_services_by_department_name(service_catalogue_data):
    response = APIClient().get(
        "/api/v1/services/",
        {"search": "ICT"},
    )

    assert response.status_code == 200
    assert len(response.data) == 2
    assert {
        item["name"] for item in response.data
    } == {
        "New staff hardware provisioning",
        "Software license installation",
    }


@pytest.mark.django_db
def test_filter_services_by_category(service_catalogue_data):
    _, category = service_catalogue_data

    response = APIClient().get(
        "/api/v1/services/",
        {"category": str(category.id)},
    )

    assert response.status_code == 200
    assert len(response.data) == 2
    assert all(item["category"] == category.id for item in response.data)


@pytest.mark.django_db
def test_filter_services_by_department(service_catalogue_data):
    department, _ = service_catalogue_data

    response = APIClient().get(
        "/api/v1/services/",
        {"department": str(department.id)},
    )

    assert response.status_code == 200
    assert len(response.data) == 2
    assert all(
        item["department"] == department.id for item in response.data
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "query_parameter",
    [
        {"category": "invalid"},
        {"department": "invalid"},
    ],
)
def test_invalid_service_filters_return_400(
    service_catalogue_data,
    query_parameter,
):
    response = APIClient().get(
        "/api/v1/services/",
        query_parameter,
    )

    assert response.status_code == 400


@pytest.mark.django_db
def test_service_response_includes_department_and_details(
    service_catalogue_data,
):
    department, category = service_catalogue_data

    response = APIClient().get(
        "/api/v1/services/",
        {"search": "New staff hardware provisioning"},
    )

    assert response.status_code == 200
    assert len(response.data) == 1

    result = response.data[0]

    assert result["department"] == department.id
    assert result["department_name"] == "ICT Services"
    assert result["category"] == category.id
    assert result["category_name"] == "Hardware Support"
    assert result["approval_person"] == "Line Manager / Head of Department"
    assert result["fulfilment_target"] == "2-5 business days"
    assert result["requirements"] == "Provide the staff member's details."
    assert result["eligibility"] == "School staff"


@pytest.mark.django_db
def test_service_response_includes_requires_purchase(
    service_catalogue_data,
):
    response = APIClient().get("/api/v1/services/")

    assert response.status_code == 200
    assert len(response.data) == 2

    for service in response.data:
        assert "requires_purchase" in service
        assert service["requires_purchase"] is False


@pytest.mark.django_db
def test_search_services_with_no_matches_returns_empty_list(
    service_catalogue_data,
):
    response = APIClient().get(
        "/api/v1/services/",
        {"search": "service-that-does-not-exist"},
    )

    assert response.status_code == 200
    assert response.data == []


@pytest.mark.django_db
def test_filter_services_by_search_category_and_department(
    service_catalogue_data,
):
    department, category = service_catalogue_data

    response = APIClient().get(
        "/api/v1/services/",
        {
            "search": "hardware",
            "category": str(category.id),
            "department": str(department.id),
        },
    )

    assert response.status_code == 200
    assert len(response.data) == 1
    assert response.data[0]["name"] == "New staff hardware provisioning"
    assert response.data[0]["category"] == category.id
    assert response.data[0]["department"] == department.id


@pytest.mark.django_db
def test_filter_services_by_category_with_no_matches_returns_empty_list(
    service_catalogue_data,
):
    empty_category = ServiceCategory.objects.create(
        name="Unused Category",
        description="A category with no services",
    )

    response = APIClient().get(
        "/api/v1/services/",
        {"category": str(empty_category.id)},
    )

    assert response.status_code == 200
    assert response.data == []


@pytest.mark.django_db
def test_service_with_empty_requirements_and_eligibility(
    service_catalogue_data,
):
    department, category = service_catalogue_data

    Service.objects.create(
        name="General staff support",
        description="General support service.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="3 business days",
        requirements="",
        eligibility="",
    )

    response = APIClient().get(
        "/api/v1/services/",
        {"search": "General staff support"},
    )

    assert response.status_code == 200
    assert len(response.data) == 1
    assert response.data[0]["requirements"] == ""
    assert response.data[0]["eligibility"] == ""
