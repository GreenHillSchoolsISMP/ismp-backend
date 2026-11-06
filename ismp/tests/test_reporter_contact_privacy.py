import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import Campus, Category, Incident, Subcategory


@pytest.fixture
def incident_with_reporter_contact(db):
    category = Category.objects.create(name="Contact privacy category")
    subcategory = Subcategory.objects.create(
        category=category,
        name="Contact privacy subcategory",
        priority="P3",
        sla="24 hours",
    )
    campus = Campus.objects.create(name="Contact privacy campus")
    return Incident.objects.create(
        reporter_name="Reporter",
        reporter_email="reporter@example.com",
        reporter_phone="0700000000",
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Contact privacy incident",
        location="Library",
        description="A report with contact information.",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-PRIVACY-0001",
    )


@pytest.mark.django_db
def test_authorized_staff_incident_list_includes_contact_details(
    incident_with_reporter_contact,
):
    staff = User.objects.create_user(
        username="privacy-staff",
        email="staff@example.com",
        is_staff=True,
    )
    client = APIClient()
    client.force_authenticate(user=staff)

    response = client.get("/api/v1/incidents/")

    assert response.status_code == 200
    data = next(
        item
        for item in response.data
        if item["ticket_number"] == incident_with_reporter_contact.ticket_number
    )
    assert data["reporter_email"] == "reporter@example.com"
    assert data["reporter_phone"] == "0700000000"


@pytest.mark.django_db
def test_authorized_staff_incident_detail_includes_contact_details(
    incident_with_reporter_contact,
):
    staff = User.objects.create_user(
        username="privacy-detail-staff",
        email="detail-staff@example.com",
        is_staff=True,
    )
    client = APIClient()
    client.force_authenticate(user=staff)

    response = client.get(
        f"/api/v1/incidents/{incident_with_reporter_contact.ticket_number}/"
    )

    assert response.status_code == 200
    assert response.data["reporter_email"] == "reporter@example.com"
    assert response.data["reporter_phone"] == "0700000000"
