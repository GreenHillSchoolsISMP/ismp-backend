import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import Campus, Category, Subcategory


@pytest.mark.django_db
def test_logged_in_user_can_submit_incident():

    user = User.objects.create_user(
        username="testuser",
        password="testpassword"
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Kampala"
    )

    category = Category.objects.create(
        name="ICT"
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )

    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post(
        "/api/v1/incidents/",
        {
            "category": category.id,
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Laptop mouse not working",
            "location": "Science Block Room 4",
            "description": "The mouse on my laptop is not working.",
        },
        format="json"
    )

    assert response.status_code == 201

    data = response.json()

    assert data["title"] == "Laptop mouse not working"
    assert data["status"] == "OPEN"
    assert data["priority"] == "P3"
    assert data["sla"] == "24 hours"
    assert data["ticket_number"].startswith("INC-")


@pytest.mark.django_db
def test_incident_submission_rejects_wrong_category_subcategory():

    user = User.objects.create_user(
        username="testuser2",
        password="testpassword"
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Kampala"
    )

    ict_category = Category.objects.create(
        name="ICT"
    )

    facilities_category = Category.objects.create(
        name="Facilities Management"
    )

    subcategory = Subcategory.objects.create(
        category=facilities_category,
        name="Routine Maintenance/Repair",
        priority="P3",
        sla="24–48 hours",
    )

    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post(
        "/api/v1/incidents/",
        {
            "category": ict_category.id,
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Broken classroom window",
            "location": "Block B Room 12",
            "description": "The classroom window is broken.",
        },
        format="json"
    )

    assert response.status_code == 400


@pytest.mark.django_db
def test_guest_can_submit_incident():

    campus = Campus.objects.create(
        name="Kibuli Campus",
        location="Kampala"
    )

    category = Category.objects.create(
        name="Facilities Management"
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Routine Maintenance/Repair",
        priority="P3",
        sla="24–48 hours",
    )

    client = APIClient()

    response = client.post(
        "/api/v1/incidents/",
        {
            "reporter_name": "John Doe",
            "reporter_email": "john@example.com",
            "reporter_phone": "0700000000",
            "category": category.id,
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Broken classroom window",
            "location": "Block B Room 12",
            "description": "The classroom window is broken.",
        },
        format="json"
    )

    assert response.status_code == 201

    data = response.json()

    assert data["reporter_name"] == "John Doe"
    assert data["reporter_email"] == "john@example.com"
    assert data["reporter_phone"] == "0700000000"

    assert data["title"] == "Broken classroom window"
    assert data["status"] == "OPEN"
    assert data["priority"] == "P3"
    assert data["sla"] == "24–48 hours"
    assert data["ticket_number"].startswith("INC-")


@pytest.mark.django_db
def test_client_cannot_override_priority_sla_status_or_ticket_number():

    user = User.objects.create_user(
        username="testuser3",
        password="testpassword"
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Kampala"
    )

    category = Category.objects.create(
        name="ICT"
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )

    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post(
        "/api/v1/incidents/",
        {
            "category": category.id,
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Laptop problem",
            "location": "Science Block",
            "description": "Laptop is not working.",

            # If a user attempts to manipulate server-controlled fields
            "priority": "P1",
            "sla": "Immediate",
            "status": "CLOSED",
            "ticket_number": "FAKE-123",
        },
        format="json"
    )

    assert response.status_code == 201

    data = response.json()

    assert data["priority"] == "P3"
    assert data["sla"] == "24 hours"
    assert data["status"] == "OPEN"
    assert data["ticket_number"] != "FAKE-123"
    assert data["ticket_number"].startswith("INC-")