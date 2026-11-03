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
def test_admin_can_configure_at_risk_minutes(admin_client):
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
            "target_minutes": 240,
            "at_risk_minutes": 90,
            "is_active": True,
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["at_risk_minutes"] == 90
    assert SLATarget.objects.get().at_risk_minutes == 90

    listed = admin_client.get("/api/v1/sla-targets/")
    assert listed.json()[0]["at_risk_minutes"] == 90


@pytest.mark.django_db
def test_sla_target_allows_an_unset_at_risk_minutes(admin_client):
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
    assert response.json()["at_risk_minutes"] is None


@pytest.mark.django_db
def test_sla_target_rejects_non_positive_at_risk_minutes(admin_client):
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
            "at_risk_minutes": 0,
            "is_active": True,
        },
        format="json",
    )

    assert response.status_code == 400
    assert "at_risk_minutes" in response.json()
    assert SLATarget.objects.count() == 0


@pytest.mark.django_db
def test_sla_target_rejects_at_risk_minutes_at_or_above_target(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(
        name="Hardware",
        department=department,
    )

    for at_risk_minutes in (60, 61):
        response = admin_client.post(
            "/api/v1/sla-targets/",
            {
                "category": category.pk,
                "priority": "P1",
                "target_minutes": 60,
                "at_risk_minutes": at_risk_minutes,
                "is_active": True,
            },
            format="json",
        )
        assert response.status_code == 400
        assert "at_risk_minutes" in response.json()
    assert SLATarget.objects.count() == 0


@pytest.mark.django_db
def test_sla_target_partial_update_validates_against_stored_target(
    admin_client,
):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(
        name="Hardware",
        department=department,
    )
    target = SLATarget.objects.create(
        category=category,
        priority="P1",
        target_minutes=60,
        is_active=True,
    )
    detail_url = f"/api/v1/sla-targets/{target.pk}/"

    rejected = admin_client.patch(
        detail_url,
        {"at_risk_minutes": 90},
        format="json",
    )
    accepted = admin_client.patch(
        detail_url,
        {"at_risk_minutes": 30},
        format="json",
    )

    assert rejected.status_code == 400
    assert "at_risk_minutes" in rejected.json()
    assert accepted.status_code == 200
    assert accepted.json()["at_risk_minutes"] == 30
    target.refresh_from_db()
    assert target.at_risk_minutes == 30


@pytest.mark.django_db
def test_sla_target_partial_update_rejects_raising_target_below_threshold(
    admin_client,
):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(
        name="Hardware",
        department=department,
    )
    target = SLATarget.objects.create(
        category=category,
        priority="P1",
        target_minutes=60,
        at_risk_minutes=30,
        is_active=True,
    )

    response = admin_client.patch(
        f"/api/v1/sla-targets/{target.pk}/",
        {"target_minutes": 20},
        format="json",
    )

    assert response.status_code == 400
    assert "target_minutes" in response.json()
    target.refresh_from_db()
    assert target.target_minutes == 60


@pytest.mark.django_db
def test_sla_target_exposes_and_validates_tier_waits(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(name="Hardware", department=department)
    response = admin_client.post(
        "/api/v1/sla-targets/",
        {
            "category": category.pk,
            "priority": "P1",
            "target_minutes": 120,
            "tier2_wait_minutes": 15,
            "tier3_wait_minutes": 30,
            "unpicked_wait_minutes": 10,
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["tier2_wait_minutes"] == 15
    assert response.json()["tier3_wait_minutes"] == 30
    assert response.json()["unpicked_wait_minutes"] == 10
    assert SLATarget.objects.get().tier3_wait_minutes == 30


@pytest.mark.django_db
def test_sla_target_tier_waits_must_be_positive(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(name="Hardware", department=department)
    for field in (
        "tier2_wait_minutes",
        "tier3_wait_minutes",
        "unpicked_wait_minutes",
    ):
        response = admin_client.post(
            "/api/v1/sla-targets/",
            {
                "category": category.pk,
                "priority": "P1",
                "target_minutes": 120,
                "tier2_wait_minutes": 15,
                "tier3_wait_minutes": 30,
                "unpicked_wait_minutes": 10,
                field: 0,
            },
            format="json",
        )
        assert response.status_code == 400
        assert field in response.json()
    assert SLATarget.objects.count() == 0


@pytest.mark.django_db
def test_sla_target_requires_tier2_before_tier3_and_validates_partial_updates(
    admin_client,
):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(name="Hardware", department=department)
    target = SLATarget.objects.create(
        category=category,
        priority="P1",
        target_minutes=120,
    )
    detail_url = f"/api/v1/sla-targets/{target.pk}/"

    rejected = admin_client.patch(
        detail_url,
        {"tier3_wait_minutes": 20},
        format="json",
    )
    assert rejected.status_code == 400
    assert "tier2_wait_minutes" in rejected.json()

    accepted = admin_client.patch(
        detail_url,
        {
            "tier2_wait_minutes": 10,
            "tier3_wait_minutes": 20,
        },
        format="json",
    )
    assert accepted.status_code == 200

    rejected = admin_client.patch(
        detail_url,
        {"tier2_wait_minutes": None},
        format="json",
    )
    assert rejected.status_code == 400
    target.refresh_from_db()
    assert target.tier2_wait_minutes == 10
    assert target.tier3_wait_minutes == 20

    cleared = admin_client.patch(
        detail_url,
        {
            "tier2_wait_minutes": None,
            "tier3_wait_minutes": None,
        },
        format="json",
    )
    assert cleared.status_code == 200
    assert cleared.json()["tier2_wait_minutes"] is None
    assert cleared.json()["tier3_wait_minutes"] is None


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

