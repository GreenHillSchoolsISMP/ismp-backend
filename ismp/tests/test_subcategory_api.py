import base64

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Service,
    ServiceCategory,
    ServiceSubcategory,
    Subcategory,
)


@pytest.fixture
def admin_client(db):
    admin = User.objects.create_user(
        username="subcategory-admin",
        is_staff=True,
    )
    client = APIClient()
    client.force_authenticate(user=admin)
    return client


@pytest.mark.django_db
def test_get_subcategories_for_selected_category():

    ict_category = Category.objects.create(
        name="ICT"
    )

    facilities_category = Category.objects.create(
        name="Facilities Management"
    )

    Subcategory.objects.create(
        category=ict_category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )

    Subcategory.objects.create(
        category=ict_category,
        name="Campus Outage",
        priority="P1",
        sla="2–4 hours",
    )

    Subcategory.objects.create(
        category=facilities_category,
        name="Routine Maintenance/Repair",
        priority="P3",
        sla="24–48 hours",
    )

    client = APIClient()

    response = client.get(
        f"/api/v1/categories/{ict_category.id}/subcategories/"
    )

    assert response.status_code == 200

    data = response.json()

    assert len(data) == 2

    assert data[0]["name"] == "Individual Hardware"
    assert data[0]["priority"] == "P3"
    assert data[0]["sla"] == "24 hours"

    assert data[1]["name"] == "Campus Outage"
    assert data[1]["priority"] == "P1"
    assert data[1]["sla"] == "2–4 hours"


@pytest.mark.django_db
def test_create_incident_subcategory(admin_client):
    category = Category.objects.create(name="ICT")

    response = admin_client.post(
        f"/api/v1/categories/{category.pk}/subcategories/",
        {
            "name": "Laptop",
            "priority": "P3",
            "sla": "24 hours",
            "description": "Laptop support",
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["category"] == category.pk
    assert response.json()["name"] == "Laptop"
    assert response.json()["department"] is None
    assert Subcategory.objects.filter(
        category=category,
        name="Laptop",
    ).exists()


@pytest.mark.django_db
def test_create_incident_subcategory_requires_admin():
    category = Category.objects.create(name="ICT")

    response = APIClient().post(
        f"/api/v1/categories/{category.pk}/subcategories/",
        {
            "name": "Laptop",
            "priority": "P3",
            "sla": "24 hours",
        },
        format="json",
    )

    assert response.status_code in (401, 403)
    assert not Subcategory.objects.filter(name="Laptop").exists()


@pytest.mark.django_db
def test_create_incident_subcategory_rejects_category_mismatch(admin_client):
    category = Category.objects.create(name="ICT")
    other_category = Category.objects.create(name="Facilities")

    response = admin_client.post(
        f"/api/v1/categories/{category.pk}/subcategories/",
        {
            "name": "Laptop",
            "priority": "P3",
            "sla": "24 hours",
            "category": other_category.pk,
        },
        format="json",
    )

    assert response.status_code == 400
    assert not Subcategory.objects.filter(name="Laptop").exists()


@pytest.mark.django_db
def test_update_incident_subcategory_with_put(admin_client):
    category = Category.objects.create(name="ICT")
    new_category = Category.objects.create(name="Facilities")
    subcategory = Subcategory.objects.create(
        category=category,
        name="Laptop",
        priority="P3",
        sla="24 hours",
        description="Old description",
    )

    response = admin_client.put(
        f"/api/v1/subcategories/{subcategory.pk}/",
        {
            "category": new_category.pk,
            "name": "Workstation",
            "priority": "P2",
            "sla": "4 hours",
            "description": "New description",
        },
        format="json",
    )

    assert response.status_code == 200
    subcategory.refresh_from_db()
    assert subcategory.category == new_category
    assert subcategory.name == "Workstation"
    assert subcategory.priority == "P2"
    assert subcategory.sla == "4 hours"
    assert subcategory.description == "New description"


@pytest.mark.django_db
def test_update_incident_subcategory_with_patch(admin_client):
    category = Category.objects.create(name="ICT")
    subcategory = Subcategory.objects.create(
        category=category,
        name="Laptop",
        priority="P3",
        sla="24 hours",
        description="Keep this",
    )

    response = admin_client.patch(
        f"/api/v1/subcategories/{subcategory.pk}/",
        {"priority": "P2"},
        format="json",
    )

    assert response.status_code == 200
    subcategory.refresh_from_db()
    assert subcategory.priority == "P2"
    assert subcategory.name == "Laptop"
    assert subcategory.description == "Keep this"


@pytest.mark.django_db
def test_delete_incident_subcategory(admin_client):
    category = Category.objects.create(name="ICT")
    subcategory = Subcategory.objects.create(
        category=category,
        name="Laptop",
        priority="P3",
        sla="24 hours",
    )

    response = admin_client.delete(
        f"/api/v1/subcategories/{subcategory.pk}/",
    )

    assert response.status_code == 204
    assert not Subcategory.objects.filter(pk=subcategory.pk).exists()


@pytest.mark.django_db
def test_delete_incident_subcategory_in_use_returns_conflict(admin_client):
    department = Department.objects.create(name="ICT Department")
    campus = Campus.objects.create(name="Main Campus")
    category = Category.objects.create(
        name="ICT",
        department=department,
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Laptop",
        priority="P3",
        sla="24 hours",
    )
    Incident.objects.create(
        category=category,
        subcategory=subcategory,
        department=department,
        campus=campus,
        title="Damaged laptop",
        location="Library",
        description="Screen is damaged",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-2026-TEST",
    )

    response = admin_client.delete(
        f"/api/v1/subcategories/{subcategory.pk}/",
    )

    assert response.status_code == 409
    assert Subcategory.objects.filter(pk=subcategory.pk).exists()


@pytest.mark.django_db
def test_create_service_catalogue_category(admin_client):
    response = admin_client.post(
        "/api/v1/service-categories/",
        {
            "name": "Software",
            "description": "Software requests",
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["name"] == "Software"
    assert ServiceCategory.objects.filter(name="Software").exists()


@pytest.mark.django_db
def test_create_service_catalogue_category_is_public():
    client = APIClient()
    response = client.post(
        "/api/v1/service-categories/",
        {"name": "Software", "description": "Software requests"},
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["name"] == "Software"
    assert ServiceCategory.objects.filter(name="Software").exists()


@pytest.mark.django_db
def test_create_service_catalogue_category_with_basic_auth():
    admin = User.objects.create_user(
        username="service-category-admin",
        password="strong-test-password",
        is_staff=True,
    )
    credentials = base64.b64encode(
        f"{admin.username}:strong-test-password".encode(),
    ).decode()
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Basic {credentials}")

    response = client.post(
        "/api/v1/service-categories/",
        {"name": "Software", "description": ""},
        format="json",
    )

    assert response.status_code == 201
    assert ServiceCategory.objects.filter(name="Software").exists()


@pytest.mark.django_db
def test_update_service_catalogue_category_with_put(admin_client):
    service_category = ServiceCategory.objects.create(
        name="Software",
        description="Old description",
    )

    response = admin_client.put(
        f"/api/v1/service-categories/{service_category.pk}/",
        {
            "name": "Licensing",
            "description": "License requests",
        },
        format="json",
    )

    assert response.status_code == 200
    service_category.refresh_from_db()
    assert service_category.name == "Licensing"
    assert service_category.description == "License requests"


@pytest.mark.django_db
def test_update_service_catalogue_category_with_patch(admin_client):
    service_category = ServiceCategory.objects.create(
        name="Software",
        description="Keep this",
    )

    response = admin_client.patch(
        f"/api/v1/service-categories/{service_category.pk}/",
        {"name": "Licensing"},
        format="json",
    )

    assert response.status_code == 200
    service_category.refresh_from_db()
    assert service_category.name == "Licensing"
    assert service_category.description == "Keep this"


@pytest.mark.django_db
def test_delete_service_catalogue_category(admin_client):
    service_category = ServiceCategory.objects.create(name="Software")

    response = admin_client.delete(
        f"/api/v1/service-categories/{service_category.pk}/",
    )

    assert response.status_code == 204
    assert not ServiceCategory.objects.filter(pk=service_category.pk).exists()


@pytest.mark.django_db
def test_delete_service_catalogue_category_in_use_returns_conflict(
    admin_client,
):
    department = Department.objects.create(name="ICT")
    service_category = ServiceCategory.objects.create(name="Software")
    Service.objects.create(
        category=service_category,
        department=department,
        name="Email account",
        description="New email account",
        approval_person="ICT Manager",
        fulfilment_target="2 days",
    )

    response = admin_client.delete(
        f"/api/v1/service-categories/{service_category.pk}/",
    )

    assert response.status_code == 409
    assert ServiceCategory.objects.filter(pk=service_category.pk).exists()


@pytest.mark.django_db
def test_get_service_subcategories_for_selected_category():
    ict_category = Category.objects.create(name="ICT")
    facilities_category = Category.objects.create(name="Facilities")
    ServiceSubcategory.objects.create(
        category=ict_category,
        name="New equipment",
        priority="P3",
        sla="24 hours",
        description="Request equipment",
    )
    ServiceSubcategory.objects.create(
        category=ict_category,
        name="Software license",
        priority="P2",
        sla="4 hours",
    )
    ServiceSubcategory.objects.create(
        category=facilities_category,
        name="Building access",
        priority="P3",
        sla="24 hours",
    )

    response = APIClient().get(
        f"/api/v1/categories/{ict_category.pk}/service-subcategories/",
    )

    assert response.status_code == 200
    data = response.json()
    assert [item["name"] for item in data] == [
        "New equipment",
        "Software license",
    ]
    assert all(item["category"] == ict_category.pk for item in data)
    assert all(item["category_name"] == "ICT" for item in data)
    assert data[0]["priority"] == "P3"
    assert data[0]["sla"] == "24 hours"


@pytest.mark.django_db
def test_create_service_subcategory_under_shared_category(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(
        name="Technology",
        department=department,
    )

    response = admin_client.post(
        f"/api/v1/categories/{category.pk}/service-subcategories/",
        {
            "name": "New equipment",
            "priority": "P3",
            "sla": "24 hours",
            "description": "Request new devices",
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["name"] == "New equipment"
    assert response.json()["priority"] == "P3"
    assert response.json()["sla"] == "24 hours"
    assert response.json()["category"] == category.pk
    assert response.json()["department"] == department.pk
    assert ServiceSubcategory.objects.filter(
        category=category,
        name="New equipment",
    ).exists()


@pytest.mark.django_db
def test_create_service_subcategory_requires_priority_and_sla(admin_client):
    category = Category.objects.create(name="Technology")

    response = admin_client.post(
        f"/api/v1/categories/{category.pk}/service-subcategories/",
        {"name": "New equipment"},
        format="json",
    )

    assert response.status_code == 400
    assert "priority" in response.json()
    assert "sla" in response.json()
    assert not ServiceSubcategory.objects.filter(name="New equipment").exists()


@pytest.mark.django_db
def test_create_service_subcategory_rejects_mismatched_parent(admin_client):
    category = Category.objects.create(name="Technology")
    other_category = Category.objects.create(name="Facilities")

    response = admin_client.post(
        f"/api/v1/categories/{category.pk}/service-subcategories/",
        {
            "name": "New equipment",
            "priority": "P3",
            "sla": "24 hours",
            "category": other_category.pk,
        },
        format="json",
    )

    assert response.status_code == 400
    assert not ServiceSubcategory.objects.filter(
        name="New equipment",
    ).exists()


@pytest.mark.django_db
def test_create_service_subcategory_rejects_invalid_priority(admin_client):
    category = Category.objects.create(name="Technology")

    response = admin_client.post(
        f"/api/v1/categories/{category.pk}/service-subcategories/",
        {
            "name": "New equipment",
            "priority": "P5",
            "sla": "24 hours",
        },
        format="json",
    )

    assert response.status_code == 400
    assert "priority" in response.json()


@pytest.mark.django_db
def test_create_service_subcategory_requires_staff_access():
    category = Category.objects.create(name="Technology")

    response = APIClient().post(
        f"/api/v1/categories/{category.pk}/service-subcategories/",
        {"name": "New equipment"},
        format="json",
    )

    assert response.status_code in (401, 403)
    assert not ServiceSubcategory.objects.filter(name="New equipment").exists()


@pytest.mark.django_db
def test_update_service_subcategory_with_put(admin_client):
    category = Category.objects.create(name="Technology")
    other_category = Category.objects.create(name="Facilities")
    subcategory = ServiceSubcategory.objects.create(
        category=category,
        name="New equipment",
        description="Old description",
    )

    response = admin_client.put(
        f"/api/v1/service-subcategories/{subcategory.pk}/",
        {
            "category": other_category.pk,
            "name": "Building access",
            "priority": "P2",
            "sla": "4 hours",
            "description": "Access card requests",
        },
        format="json",
    )

    assert response.status_code == 200
    subcategory.refresh_from_db()
    assert subcategory.category == other_category
    assert subcategory.name == "Building access"
    assert subcategory.priority == "P2"
    assert subcategory.sla == "4 hours"
    assert subcategory.description == "Access card requests"


@pytest.mark.django_db
def test_update_service_subcategory_with_patch(admin_client):
    category = Category.objects.create(name="Technology")
    subcategory = ServiceSubcategory.objects.create(
        category=category,
        name="New equipment",
        priority="P3",
        sla="24 hours",
        description="Keep this",
    )

    response = admin_client.patch(
        f"/api/v1/service-subcategories/{subcategory.pk}/",
        {"name": "Replacement equipment", "sla": "12 hours"},
        format="json",
    )

    assert response.status_code == 200
    subcategory.refresh_from_db()
    assert subcategory.name == "Replacement equipment"
    assert subcategory.priority == "P3"
    assert subcategory.sla == "12 hours"
    assert subcategory.description == "Keep this"


@pytest.mark.django_db
def test_delete_service_subcategory(admin_client):
    category = Category.objects.create(name="Technology")
    subcategory = ServiceSubcategory.objects.create(
        category=category,
        name="New equipment",
        priority="P3",
        sla="24 hours",
    )

    response = admin_client.delete(
        f"/api/v1/service-subcategories/{subcategory.pk}/",
    )

    assert response.status_code == 204
    assert not ServiceSubcategory.objects.filter(pk=subcategory.pk).exists()