import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import Campus, Category, Incident, Subcategory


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


@pytest.mark.django_db
def test_incident_submission_requires_title():

    user = User.objects.create_user(
        username="validationuser",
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
            "location": "Science Block Room 4",
            "description": "The laptop is not working.",
        },
        format="json"
    )

    assert response.status_code == 400
    assert "title" in response.json()

@pytest.mark.django_db
def test_incident_submission_requires_campus():

    user = User.objects.create_user(
        username="campusvalidation",
        password="testpassword"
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
            "title": "Laptop problem",
            "location": "Science Block Room 4",
            "description": "The laptop is not working.",
        },
        format="json"
    )

    assert response.status_code == 400
    assert "campus" in response.json()

@pytest.mark.django_db
def test_incident_submission_rejects_invalid_category():

    user = User.objects.create_user(
        username="invalidcategory",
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
            "category": 9999,
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Laptop problem",
            "location": "Science Block",
            "description": "The laptop is not working.",
        },
        format="json"
    )

    assert response.status_code == 400
    assert "category" in response.json()

@pytest.mark.django_db
def test_incident_submission_rejects_invalid_subcategory():

    user = User.objects.create_user(
        username="invalidsubcategory",
        password="testpassword"
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Kampala"
    )

    category = Category.objects.create(
        name="ICT"
    )

    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post(
        "/api/v1/incidents/",
        {
            "category": category.id,
            "subcategory": 9999,
            "campus": campus.id,
            "title": "Laptop problem",
            "location": "Science Block",
            "description": "The laptop is not working.",
        },
        format="json"
    )

    assert response.status_code == 400
    assert "subcategory" in response.json()

@pytest.mark.django_db
def test_incident_submission_requires_description():

    user = User.objects.create_user(
        username="descriptionvalidation",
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
            "location": "Science Block Room 4",
        },
        format="json"
    )

    assert response.status_code == 400
    assert "description" in response.json()


@pytest.mark.django_db
def test_incident_submission_rejects_invalid_campus():

    user = User.objects.create_user(
        username="invalidcampus",
        password="testpassword"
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
            "campus": 9999,
            "title": "Laptop problem",
            "location": "Science Block",
            "description": "The laptop is not working.",
        },
        format="json"
    )

    assert response.status_code == 400
    assert "campus" in response.json()


@pytest.mark.django_db
def test_authenticated_user_is_saved_as_requester():

    user = User.objects.create_user(
        username="requesteruser",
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
            "description": "The laptop is not working.",
        },
        format="json"
    )

    assert response.status_code == 201

    incident = Incident.objects.get(
        ticket_number=response.json()["ticket_number"]
    )

    assert incident.requester == user


@pytest.mark.django_db
def test_guest_submission_has_no_requester():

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

    response = client.post(
        "/api/v1/incidents/",
        {
            "category": category.id,
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Laptop problem",
            "location": "Science Block",
            "description": "The laptop is not working.",
        },
        format="json"
    )

    assert response.status_code == 201

    incident = Incident.objects.get(
        ticket_number=response.json()["ticket_number"]
    )

    assert incident.requester is None


@pytest.mark.django_db
def test_incident_submission_saves_required_by():

    user = User.objects.create_user(
        username="requiredbyuser",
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

    required_by = "2026-10-10T10:00:00Z"

    response = client.post(
        "/api/v1/incidents/",
        {
            "category": category.id,
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Projector problem",
            "location": "Science Block",
            "required_by": required_by,
            "description": "The projector is not working.",
        },
        format="json"
    )

    assert response.status_code == 201

    incident = Incident.objects.get(
        ticket_number=response.json()["ticket_number"]
    )

    assert incident.required_by is not None


@pytest.mark.django_db
def test_incident_submission_returns_required_by():

    user = User.objects.create_user(
        username="requiredbyresponse",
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

    required_by = "2026-10-10T10:00:00Z"

    response = client.post(
        "/api/v1/incidents/",
        {
            "category": category.id,
            "subcategory": subcategory.id,
            "campus": campus.id,
            "title": "Projector problem",
            "location": "Science Block",
            "required_by": required_by,
            "description": "The projector is not working.",
        },
        format="json"
    )

    assert response.status_code == 201
    from datetime import datetime

    returned_required_by = datetime.fromisoformat(
        response.json()["required_by"]
    )
    submitted_required_by = datetime.fromisoformat(
        required_by.replace("Z", "+00:00")
    )

    assert returned_required_by == submitted_required_by

@pytest.mark.django_db
def test_incident_submission_rejects_invalid_required_by():

    user = User.objects.create_user(
        username="invalidrequiredby",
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
            "title": "Projector problem",
            "location": "Science Block",
            "required_by": "not-a-date",
            "description": "The projector is not working.",
        },
        format="json"
    )

    assert response.status_code == 400
    assert "required_by" in response.json()


@pytest.mark.django_db
def test_submitted_incident_keeps_selected_category_and_subcategory():
    campus = Campus.objects.create(
        name="Selection Test Campus",
        location="Kampala",
    )

    ict_category = Category.objects.create(
        name="ICT",
    )

    facilities_category = Category.objects.create(
        name="Facilities",
    )

    selected_subcategory = Subcategory.objects.create(
        category=ict_category,
        name="Laptop Hardware Issue",
        priority="P2",
        sla="4 hours",
    )

    Subcategory.objects.create(
        category=facilities_category,
        name="Broken Window",
        priority="P3",
        sla="24 hours",
    )

    client = APIClient()

    response = client.post(
        "/api/v1/incidents/",
        {
            "category": ict_category.id,
            "subcategory": selected_subcategory.id,
            "campus": campus.id,
            "title": "Laptop mouse is not working",
            "location": "Science Block",
            "description": "The laptop mouse stopped working.",
        },
        format="json",
    )

    assert response.status_code == 201

    incident = Incident.objects.get(
        ticket_number=response.json()["ticket_number"]
    )

    assert incident.category_id == ict_category.id
    assert incident.subcategory_id == selected_subcategory.id