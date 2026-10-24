import pytest
from rest_framework.test import APIClient

from ismp.models import Department, Service, ServiceCategory

PAYLOAD = {
    "name": "Projector booking",
    "description": "Book a projector for a lesson or event.",
    "approval_person": "Head of Department",
    "fulfilment_target": "1 business day",
}


@pytest.fixture
def department(db):
    return Department.objects.create(
        name="ICT Services",
        description="Information and communication technology services",
    )


@pytest.fixture
def service(department):
    category = ServiceCategory.objects.create(name="ICT Services")
    return Service.objects.create(
        name="Wi-Fi access",
        description="Request Wi-Fi access.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2 business days",
    )


def post_service(client, department_id, data):
    return client.post(
        f"/api/v1/departments/{department_id}/services/",
        data,
        content_type="application/json",
    )


@pytest.mark.django_db
def test_admin_can_add_service_under_department(admin_client, department):
    response = post_service(admin_client, department.pk, PAYLOAD)

    assert response.status_code == 201, response.content
    service = Service.objects.get(name="Projector booking")
    assert service.department_id == department.pk
    assert service.category.name == department.name
    assert service.is_active is True


@pytest.mark.django_db
def test_add_service_requires_admin(department):
    response = post_service(APIClient(), department.pk, PAYLOAD)

    assert response.status_code in (401, 403)
    assert not Service.objects.filter(name="Projector booking").exists()


@pytest.mark.django_db
def test_add_service_to_unknown_department_returns_404(admin_client):
    response = post_service(admin_client, 99999, PAYLOAD)

    assert response.status_code == 404


@pytest.mark.django_db
def test_add_service_requires_approval_person(admin_client, department):
    data = {k: v for k, v in PAYLOAD.items() if k != "approval_person"}

    response = post_service(admin_client, department.pk, data)

    assert response.status_code == 400
    assert "approval_person" in response.json()


@pytest.mark.django_db
def test_admin_can_edit_service_with_put(admin_client, service, department):
    response = admin_client.put(
        f"/api/v1/services/{service.pk}/",
        {**PAYLOAD, "department": department.pk},
        content_type="application/json",
    )

    assert response.status_code == 200, response.content
    service.refresh_from_db()
    assert service.name == "Projector booking"


@pytest.mark.django_db
def test_admin_can_withdraw_service_with_patch(admin_client, service):
    response = admin_client.patch(
        f"/api/v1/services/{service.pk}/",
        {"is_active": False},
        content_type="application/json",
    )

    assert response.status_code == 200, response.content
    service.refresh_from_db()
    assert service.is_active is False


@pytest.mark.django_db
def test_edit_service_requires_admin(service):
    client = APIClient()
    url = f"/api/v1/services/{service.pk}/"

    put = client.put(url, PAYLOAD, format="json")
    patch = client.patch(url, {"name": "Hacked"}, format="json")

    assert put.status_code in (401, 403)
    assert patch.status_code in (401, 403)
    service.refresh_from_db()
    assert service.name == "Wi-Fi access"


@pytest.mark.django_db
def test_service_details_stay_public(service):
    response = APIClient().get(f"/api/v1/services/{service.pk}/")

    assert response.status_code == 200
    assert response.json()["name"] == "Wi-Fi access"
