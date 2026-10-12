import pytest
from rest_framework.test import APIClient

from ismp.models import Category


@pytest.mark.django_db
def test_get_categories_returns_available_categories():

    Category.objects.create(
        name="ICT"
    )

    Category.objects.create(
        name="Facilities Management"
    )

    client = APIClient()

    response = client.get("/api/v1/categories/")

    assert response.status_code == 200

    data = response.json()

    assert len(data) == 2
    assert data[0]["name"] == "ICT"
    assert data[1]["name"] == "Facilities Management"

@pytest.mark.django_db
def test_get_categories_can_search_by_name():
    Category.objects.create(name="ICT")
    Category.objects.create(name="Facilities Management")
    Category.objects.create(name="Transport")

    client = APIClient()

    response = client.get(
        "/api/v1/categories/?search=facilities"
    )

    assert response.status_code == 200

    data = response.json()

    assert len(data) == 1
    assert data[0]["name"] == "Facilities Management"


@pytest.mark.django_db
def test_get_categories_search_ignores_extra_spaces():
    Category.objects.create(name="Facilities Management")
    Category.objects.create(name="ICT")

    client = APIClient()

    response = client.get(
        "/api/v1/categories/",
        {"search": "  facilities  "},
    )

    assert response.status_code == 200

    data = response.json()

    assert len(data) == 1
    assert data[0]["name"] == "Facilities Management"


@pytest.mark.django_db
def test_get_categories_returns_empty_list_when_no_match():
    Category.objects.create(name="ICT")
    Category.objects.create(name="Transport")

    client = APIClient()

    response = client.get(
        "/api/v1/categories/?search=NonexistentDepartment"
    )

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.django_db
def test_get_categories_returns_all_when_search_contains_only_spaces():
    Category.objects.create(name="ICT")
    Category.objects.create(name="Transport")

    client = APIClient()

    response = client.get(
        "/api/v1/categories/",
        {"search": "   "},
    )

    assert response.status_code == 200

    data = response.json()

    assert len(data) == 2
    assert {category["name"] for category in data} == {
        "ICT",
        "Transport",
    }
