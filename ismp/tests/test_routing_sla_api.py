import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    RoutingRule,
    SLATarget,
)


@pytest.fixture
def admin_client(db):
    admin = User.objects.create_user(
        username="routing-sla-admin",
        is_staff=True,
    )
    client = APIClient()
    client.force_authenticate(user=admin)
    return client


@pytest.mark.django_db
def test_routing_rules_list_requires_admin():
    response = APIClient().get("/api/v1/routing-rules/")
    assert response.status_code in (401, 403)


@pytest.mark.django_db
def test_admin_can_create_and_list_routing_rule(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(
        name="Hardware",
        department=department,
    )
    campus = Campus.objects.create(
        name="Kibuli Campus",
        location="Kampala",
    )
    destination_campus = Campus.objects.create(
        name="Entebbe Campus",
        location="Entebbe",
    )

    response = admin_client.post(
        "/api/v1/routing-rules/",
        {
            "ticket_type": "INCIDENT",
            "category": category.pk,
            "campus": campus.pk,
            "destination_campus": destination_campus.pk,
            "is_default": False,
            "is_active": True,
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["category_name"] == "Hardware"
    assert response.json()["campus_name"] == "Kibuli Campus"
    assert response.json()["destination_campus_name"] == "Entebbe Campus"
    assert RoutingRule.objects.count() == 1

    response = admin_client.get("/api/v1/routing-rules/")
    assert response.status_code == 200
    assert len(response.json()) == 1

@pytest.mark.django_db
def test_routing_rule_rejects_default_with_category(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(
        name="Hardware",
        department=department,
    )

    response = admin_client.post(
        "/api/v1/routing-rules/",
        {
            "ticket_type": "INCIDENT",
            "category": category.pk,
            "is_default": True,
            "is_active": True,
        },
        format="json",
    )

    assert response.status_code == 400
    assert RoutingRule.objects.count() == 0


@pytest.mark.django_db
def test_admin_can_create_sla_target(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(
        name="Hardware",
        department=department,
    )

    response = admin_client.post(
        "/api/v1/sla-targets/",
        {
            "category": category.pk,
            "priority": "P1",
            "target_minutes": 60,
            "is_active": True,
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["category_name"] == "Hardware"
    assert response.json()["priority"] == "P1"
    assert response.json()["target_minutes"] == 60
    assert SLATarget.objects.count() == 1


@pytest.mark.django_db
def test_sla_target_rejects_zero_minutes(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(
        name="Hardware",
        department=department,
    )

    response = admin_client.post(
        "/api/v1/sla-targets/",
        {
            "category": category.pk,
            "priority": "P1",
            "target_minutes": 0,
            "is_active": True,
        },
        format="json",
    )

    assert response.status_code == 400
    assert SLATarget.objects.count() == 0


@pytest.mark.django_db
def test_sla_target_api_requires_admin():
    response = APIClient().post(
        "/api/v1/sla-targets/",
        {
            "category": 1,
            "priority": "P1",
            "target_minutes": 60,
        },
        format="json",
    )
    assert response.status_code in (401, 403)

@pytest.mark.django_db
def test_service_routing_rule_rejects_incident_category(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(name="Hardware", department=department)
    destination = Campus.objects.create(name="Kibuli", location="Kampala")

    response = admin_client.post(
        "/api/v1/routing-rules/",
        {
            "ticket_type": "SERVICE",
            "category": category.pk,
            "destination_campus": destination.pk,
            "is_active": True,
        },
        format="json",
    )

    assert response.status_code == 400
    assert RoutingRule.objects.count() == 0


