import base64

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    RoutingRule,
    Service,
    ServiceCategory,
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
def test_incident_routing_changes_campus_but_preserves_department():
    department = Department.objects.create(name="ICT Department")
    source_campus = Campus.objects.create(name="Main Campus")
    destination_campus = Campus.objects.create(name="North Campus")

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

    RoutingRule.objects.create(
        ticket_type="INCIDENT",
        category=category,
        campus=source_campus,
        destination_campus=destination_campus,
        is_active=True,
    )

    client = APIClient()
    response = client.post(
        "/api/v1/incidents/",
        {
            "department": department.pk,
            "category": category.pk,
            "subcategory": subcategory.pk,
            "campus": source_campus.pk,
            "reporter_name": "Test Reporter",
            "reporter_email": "reporter@example.com",
            "consent_given": True,
            "title": "Laptop problem",
            "location": "Library",
            "description": "The laptop will not start.",
        },
        format="json",
    )

    assert response.status_code == 201, response.data

    incident = Incident.objects.get(pk=response.data["id"])
    assert incident.campus_id == destination_campus.pk
    assert incident.department_id == department.pk
