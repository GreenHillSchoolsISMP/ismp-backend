from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from ismp.models import Campus, Category, Department, Incident, Subcategory

URL = "/api/v1/incidents/"


@pytest.fixture
def payload(db):
    department = Department.objects.create(name="ICT Department")
    campus = Campus.objects.create(name="Main Campus")
    category = Category.objects.create(name="ICT", department=department)
    subcategory = Subcategory.objects.create(
        category=category, name="Laptop", priority="P3", sla="24 hours"
    )
    return {
        "department": department.pk,
        "category": category.pk,
        "subcategory": subcategory.pk,
        "campus": campus.pk,
        "title": "Laptop problem",
        "location": "Library",
        "description": "The laptop will not start.",
    }


def test_anonymous_report_discards_contact_details(payload):
    payload.update(
        is_anonymous=True,
        reporter_name="Jane",
        reporter_email="jane@example.com",
        reporter_phone="0700000000",
    )
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.is_anonymous is True
    assert incident.reporter_name == ""
    assert incident.reporter_email == ""
    assert incident.reporter_phone == ""


def test_report_with_contact_details_keeps_them(payload):
    payload.update(reporter_name="Jane", reporter_email="jane@example.com")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.reporter_email == "jane@example.com"


def test_report_can_include_a_map_pin(payload):
    payload.update(latitude="0.347596", longitude="32.582520")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 201
    incident = Incident.objects.get(ticket_number=response.data["ticket_number"])
    assert incident.latitude == Decimal("0.347596")
    assert incident.longitude == Decimal("32.582520")


def test_report_rejects_a_single_coordinate(payload):
    payload.update(latitude="0.347596")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 400
    assert "latitude" in response.data


def test_report_rejects_out_of_range_coordinates(payload):
    payload.update(latitude="500", longitude="32.58")
    response = APIClient().post(URL, payload, format="json")

    assert response.status_code == 400