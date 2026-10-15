import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import Category, Department, Subcategory


@pytest.fixture
def admin_client(db):
    admin = User.objects.create_user(
        username="category-admin",
        is_staff=True,
    )
    client = APIClient()
    client.force_authenticate(user=admin)
    return client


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


@pytest.mark.django_db
def test_create_category(admin_client):
    department = Department.objects.create(name="ICT")

    response = admin_client.post(
        "/api/v1/categories/",
        {
            "name": "Hardware",
            "description": "Devices and peripherals",
            "department": department.pk,
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json() == {
        "id": Category.objects.get(name="Hardware").pk,
        "name": "Hardware",
        "description": "Devices and peripherals",
        "department": department.pk,
        "department_name": department.name,
    }


@pytest.mark.django_db
def test_create_category_rejects_non_admin():
    response = APIClient().post(
        "/api/v1/categories/",
        {"name": "Hardware"},
        format="json",
    )

    assert response.status_code in (401, 403)
    assert not Category.objects.filter(name="Hardware").exists()


@pytest.mark.django_db
def test_update_category_with_put(admin_client):
    department = Department.objects.create(name="ICT")
    new_department = Department.objects.create(name="Facilities")
    category = Category.objects.create(
        name="Hardware",
        department=department,
    )

    response = admin_client.put(
        f"/api/v1/categories/{category.pk}/",
        {
            "name": "Equipment",
            "description": "Physical equipment",
            "department": new_department.pk,
        },
        format="json",
    )

    assert response.status_code == 200
    category.refresh_from_db()
    assert category.name == "Equipment"
    assert category.description == "Physical equipment"
    assert category.department == new_department
    assert response.json()["department_name"] == new_department.name


@pytest.mark.django_db
def test_update_category_with_patch_changes_only_provided_fields(admin_client):
    category = Category.objects.create(
        name="Hardware",
        description="Devices",
    )

    response = admin_client.patch(
        f"/api/v1/categories/{category.pk}/",
        {"name": "Equipment"},
        format="json",
    )

    assert response.status_code == 200
    category.refresh_from_db()
    assert category.name == "Equipment"
    assert category.description == "Devices"


@pytest.mark.django_db
def test_update_category_returns_validation_error_for_missing_name(admin_client):
    category = Category.objects.create(name="Hardware")

    response = admin_client.put(
        f"/api/v1/categories/{category.pk}/",
        {"description": "No name provided"},
        format="json",
    )

    assert response.status_code == 400
    category.refresh_from_db()
    assert category.name == "Hardware"


@pytest.mark.django_db
def test_delete_category(admin_client):
    category = Category.objects.create(name="Hardware")

    response = admin_client.delete(
        f"/api/v1/categories/{category.pk}/",
    )

    assert response.status_code == 204
    assert not Category.objects.filter(pk=category.pk).exists()


@pytest.mark.django_db
def test_delete_category_in_use_returns_conflict(admin_client):
    category = Category.objects.create(name="Hardware")
    Subcategory.objects.create(
        category=category,
        name="Laptop",
        priority="P3",
        sla="24 hours",
    )

    response = admin_client.delete(
        f"/api/v1/categories/{category.pk}/",
    )

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "Category cannot be deleted because it is in use."
    )
    assert Category.objects.filter(pk=category.pk).exists()


@pytest.mark.django_db
def test_category_detail_mutations_return_not_found_for_unknown_id(
    admin_client,
):
    path = "/api/v1/categories/999999/"

    assert admin_client.put(path, {"name": "Missing"}).status_code == 404
    assert admin_client.patch(path, {"name": "Missing"}).status_code == 404
    assert admin_client.delete(path).status_code == 404
