import pytest
from django.core.management import call_command
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.incident_title_defaults import INCIDENT_TITLE_DEFAULTS
from ismp.models import (
    Category,
    Department,
    IncidentTitleOption,
    Subcategory,
)

# Change this to the file name of your seed command if it is different.
SEED_COMMAND = "seed_initial_configuration"

URL_NAME = "incident-title-options"


@pytest.fixture
def api_client():
    return APIClient()


def make_subcategory(department_name, name):
    department = Department.objects.create(
        name=department_name, description=""
    )
    category = Category.objects.create(
        department=department, name=department_name, description=""
    )
    return Subcategory.objects.create(
        category=category,
        name=name,
        priority="P1",
        sla="2–4 hours",
        description="",
    )


@pytest.fixture
def subcategory(db):
    return make_subcategory("ICT", "Campus Outage")


@pytest.fixture
def other_subcategory(db):
    return make_subcategory("Security", "Active Safety Breach")


@pytest.mark.django_db
def test_returns_active_options_for_the_subcategory_in_order(
    api_client, subcategory, other_subcategory
):
    IncidentTitleOption.objects.create(
        subcategory=subcategory, title="Second", sort_order=2
    )
    IncidentTitleOption.objects.create(
        subcategory=subcategory, title="First", sort_order=1
    )
    IncidentTitleOption.objects.create(
        subcategory=subcategory,
        title="Hidden",
        sort_order=3,
        is_active=False,
    )
    IncidentTitleOption.objects.create(
        subcategory=other_subcategory, title="Elsewhere", sort_order=1
    )

    response = api_client.get(
        reverse(URL_NAME), {"subcategory": subcategory.pk}
    )

    assert response.status_code == 200
    assert [item["title"] for item in response.json()] == [
        "First",
        "Second",
    ]


@pytest.mark.django_db
def test_endpoint_is_open_without_login(api_client, subcategory):
    IncidentTitleOption.objects.create(
        subcategory=subcategory, title="Entire campus internet down"
    )

    response = api_client.get(
        reverse(URL_NAME), {"subcategory": subcategory.pk}
    )

    assert response.status_code == 200
    assert len(response.json()) == 1


@pytest.mark.django_db
def test_unknown_subcategory_returns_empty_list(api_client):
    response = api_client.get(reverse(URL_NAME), {"subcategory": 999999})

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.django_db
@pytest.mark.parametrize("params", [{}, {"subcategory": "abc"}])
def test_missing_or_invalid_subcategory_returns_400(api_client, params):
    response = api_client.get(reverse(URL_NAME), params)

    assert response.status_code == 400
    assert "subcategory" in response.json()


@pytest.mark.django_db
def test_seed_command_loads_default_options_once():
    call_command(SEED_COMMAND)

    expected = sum(
        len(titles) * Subcategory.objects.filter(name=name).count()
        for name, titles in INCIDENT_TITLE_DEFAULTS.items()
    )
    assert IncidentTitleOption.objects.count() == expected

    campus_outage = Subcategory.objects.get(name="Campus Outage")
    assert campus_outage.title_options.count() == 6

    # Running the command again must not create duplicates.
    call_command(SEED_COMMAND)
    assert IncidentTitleOption.objects.count() == expected


@pytest.mark.django_db
def test_seed_command_keeps_options_an_admin_switched_off():
    call_command(SEED_COMMAND)
    option = IncidentTitleOption.objects.get(title="Printer jam")
    option.is_active = False
    option.save(update_fields=["is_active"])

    call_command(SEED_COMMAND)

    option.refresh_from_db()
    assert option.is_active is False