import pytest
from django.core.management import call_command
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import (
    Department,
    Service,
    ServiceCategory,
    ServiceTitleOption,
    Subcategory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def service():
    department, _ = Department.objects.get_or_create(
        name="Test Department", defaults={"description": ""}
    )
    category, _ = ServiceCategory.objects.get_or_create(name="Test Department")
    return Service.objects.create(
        name="Test service",
        description="Test service",
        category=category,
        department=department,
        approval_person="Approver",
        fulfilment_target="2 days",
    )


def test_lists_active_titles_in_order_without_login(service):
    ServiceTitleOption.objects.create(service=service, title="Second", sort_order=2)
    ServiceTitleOption.objects.create(service=service, title="First", sort_order=1)
    ServiceTitleOption.objects.create(
        service=service, title="Hidden", sort_order=3, is_active=False
    )

    response = APIClient().get(
        reverse("service-title-options"), {"service": service.id}
    )

    assert response.status_code == 200
    assert [row["title"] for row in response.data] == ["First", "Second"]
    assert set(response.data[0]) == {"id", "title"}


def test_titles_change_with_the_selected_service(service):
    other = Service.objects.create(
        name="Other service",
        description="Other service",
        category=service.category,
        department=service.department,
        approval_person="Approver",
        fulfilment_target="2 days",
    )
    ServiceTitleOption.objects.create(service=service, title="For first")
    ServiceTitleOption.objects.create(service=other, title="For second")

    response = APIClient().get(
        reverse("service-title-options"), {"service": other.id}
    )

    assert [row["title"] for row in response.data] == ["For second"]


@pytest.mark.parametrize("params", [{}, {"service": "abc"}])
def test_requires_numeric_service_id(params):
    response = APIClient().get(reverse("service-title-options"), params)
    assert response.status_code == 400


def test_seed_gives_every_service_six_titles():
    call_command("seed_service_catalogue")
    for service in Service.objects.all():
        assert service.title_options.count() == 6, service.name


def test_access_software_is_a_service_not_an_incident():
    call_command("seed_initial_configuration")
    call_command("seed_service_catalogue")

    assert Service.objects.filter(
        name="Access/Software Provisioning", department__name="ICT"
    ).exists()
    assert not Subcategory.objects.filter(
        name="Access/Software Provisioning", is_active=True
    ).exists()