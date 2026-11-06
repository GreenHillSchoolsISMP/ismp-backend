
from datetime import datetime

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient
from ismp.models import RoutingRule

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Subcategory,
    TicketAuditEntry,
)



def create_incident_setup(
    department_name="ICT Department",
    category_name="ICT",
    subcategory_name="Individual Hardware",
    priority="P3",
    sla="24 hours",
):
    """Create a department, category, subcategory, and campus for a test."""

    department = Department.objects.create(
        name=department_name,
    )

    category = Category.objects.create(
        name=category_name,
        department=department,
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name=subcategory_name,
        priority=priority,
        sla=sla,
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Kampala",
    )

    return department, category, subcategory, campus


def incident_payload(department, category, subcategory, campus, **extra):
    """Build an incident request payload for tests."""

    payload = {
        "category": category.id,
        "subcategory": subcategory.id,
        "title": "Laptop problem",
        "location": "Science Block",
        "description": "The laptop is not working.",
    }

    # Include the department only when one was supplied.
    if department is not None:
        payload["department"] = department.id

    # Include the campus only when one was supplied.
    if campus is not None:
        payload["campus"] = campus.id

    payload.update(extra)
    return payload


@pytest.mark.django_db
def test_logged_in_user_can_submit_incident():
    user = User.objects.create_user(
        username="testuser",
        password="testpassword",
    )

    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            category,
            subcategory,
            campus,
            title="Laptop mouse not working",
            location="Science Block Room 4",
            description="The mouse on my laptop is not working.",
        ),
        format="json",
    )

    assert response.status_code == 201

    data = response.json()

    assert data["title"] == "Laptop mouse not working"
    assert data["status"] == "OPEN"
    assert data["priority"] == "P3"
    assert data["sla"] == "24 hours"
    assert data["ticket_number"].startswith("INC-")
    assert data["department"] == department.id
    assert data["department_name"] == department.name
    incident = Incident.objects.get(ticket_number=data["ticket_number"])
    marker = TicketAuditEntry.objects.get(
        incident=incident,
        action=TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED,
    )
    assert marker.new_value == incident.status
    assert marker.created_at == incident.created_at


@pytest.mark.django_db
def test_incident_submission_rejects_wrong_category_subcategory():
    department, ict_category, _, campus = create_incident_setup()

    facilities_department = Department.objects.create(
        name="Facilities Department",
    )

    facilities_category = Category.objects.create(
        name="Facilities Management",
        department=facilities_department,
    )

    facilities_subcategory = Subcategory.objects.create(
        category=facilities_category,
        name="Routine Maintenance/Repair",
        priority="P3",
        sla="24–48 hours",
    )

    client = APIClient()

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            ict_category,
            facilities_subcategory,
            campus,
            title="Broken classroom window",
            description="The classroom window is broken.",
        ),
        format="json",
    )

    assert response.status_code == 400


@pytest.mark.django_db
def test_guest_can_submit_incident():
    department, category, subcategory, campus = create_incident_setup(
        department_name="Facilities Department",
        category_name="Facilities Management",
        subcategory_name="Routine Maintenance/Repair",
        priority="P3",
        sla="24–48 hours",
    )

    client = APIClient()

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            category,
            subcategory,
            campus,
            reporter_name="John Doe",
            reporter_email="john@example.com",
            reporter_phone="0700000000",
            title="Broken classroom window",
            consent_given=True,
            location="Block B Room 12",
            description="The classroom window is broken.",
        ),
        format="json",
    )

    assert response.status_code == 201

    data = response.json()

    assert data["reporter_name"] == "John Doe"
    assert data["reporter_email"] is None
    assert data["reporter_phone"] is None
    incident = Incident.objects.get(pk=data["id"])
    assert incident.reporter_email == "john@example.com"
    assert incident.reporter_phone == "0700000000"
    assert data["title"] == "Broken classroom window"
    assert data["status"] == "OPEN"
    assert data["priority"] == "P3"
    assert data["sla"] == "24–48 hours"
    assert data["ticket_number"].startswith("INC-")
    assert data["department"] == department.id


@pytest.mark.django_db
def test_client_cannot_override_priority_sla_status_or_ticket_number():
    user = User.objects.create_user(
        username="testuser3",
        password="testpassword",
    )

    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            category,
            subcategory,
            campus,
            title="Laptop problem",
            location="Science Block",
            description="Laptop is not working.",
            priority="P1",
            sla="Immediate",
            status="CLOSED",
            ticket_number="FAKE-123",
        ),
        format="json",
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
    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()

    payload = incident_payload(
        department,
        category,
        subcategory,
        campus,
    )
    payload.pop("title")

    response = client.post(
        "/api/v1/incidents/",
        payload,
        format="json",
    )

    assert response.status_code == 400
    assert "title" in response.json()


@pytest.mark.django_db
def test_incident_submission_requires_campus():
    department, category, subcategory, _ = create_incident_setup()

    client = APIClient()

    payload = incident_payload(
        department,
        category,
        subcategory,
        campus=None,
    )

    response = client.post(
        "/api/v1/incidents/",
        payload,
        format="json",
    )

    assert response.status_code == 400
    assert "campus" in response.json()


@pytest.mark.django_db
def test_incident_submission_rejects_invalid_category():
    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()

    payload = incident_payload(
        department,
        category,
        subcategory,
        campus,
    )
    payload["category"] = 9999

    response = client.post(
        "/api/v1/incidents/",
        payload,
        format="json",
    )

    assert response.status_code == 400
    assert "category" in response.json()


@pytest.mark.django_db
def test_incident_submission_rejects_invalid_subcategory():
    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()

    payload = incident_payload(
        department,
        category,
        subcategory,
        campus,
    )
    payload["subcategory"] = 9999

    response = client.post(
        "/api/v1/incidents/",
        payload,
        format="json",
    )

    assert response.status_code == 400
    assert "subcategory" in response.json()


@pytest.mark.django_db
def test_incident_submission_requires_description():
    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()

    payload = incident_payload(
        department,
        category,
        subcategory,
        campus,
    )
    payload.pop("description")

    response = client.post(
        "/api/v1/incidents/",
        payload,
        format="json",
    )

    assert response.status_code == 400
    assert "description" in response.json()


@pytest.mark.django_db
def test_incident_submission_rejects_invalid_campus():
    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()

    payload = incident_payload(
        department,
        category,
        subcategory,
        campus,
    )
    payload["campus"] = 9999

    response = client.post(
        "/api/v1/incidents/",
        payload,
        format="json",
    )

    assert response.status_code == 400
    assert "campus" in response.json()


@pytest.mark.django_db
def test_authenticated_user_is_saved_as_requester():
    user = User.objects.create_user(
        username="requesteruser",
        password="testpassword",
    )

    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            category,
            subcategory,
            campus,
        ),
        format="json",
    )

    assert response.status_code == 201

    incident = Incident.objects.get(
        ticket_number=response.json()["ticket_number"],
    )

    assert incident.requester == user
    assert incident.department_id == department.id


@pytest.mark.django_db
def test_guest_submission_has_no_requester():
    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            category,
            subcategory,
            campus,
        ),
        format="json",
    )

    assert response.status_code == 201

    incident = Incident.objects.get(
        ticket_number=response.json()["ticket_number"],
    )

    assert incident.requester is None
    assert incident.department_id == department.id


@pytest.mark.django_db
def test_incident_submission_saves_required_by():
    user = User.objects.create_user(
        username="requiredbyuser",
        password="testpassword",
    )

    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()
    client.force_authenticate(user=user)

    required_by = "2026-10-10T10:00:00Z"

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            category,
            subcategory,
            campus,
            title="Projector problem",
            location="Science Block",
            required_by=required_by,
            description="The projector is not working.",
        ),
        format="json",
    )

    assert response.status_code == 201

    incident = Incident.objects.get(
        ticket_number=response.json()["ticket_number"],
    )

    assert incident.required_by is not None


@pytest.mark.django_db
def test_incident_submission_returns_required_by():
    user = User.objects.create_user(
        username="requiredbyresponse",
        password="testpassword",
    )

    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()
    client.force_authenticate(user=user)

    required_by = "2026-10-10T10:00:00Z"

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            category,
            subcategory,
            campus,
            title="Projector problem",
            location="Science Block",
            required_by=required_by,
            description="The projector is not working.",
        ),
        format="json",
    )

    assert response.status_code == 201

    returned_required_by = datetime.fromisoformat(
        response.json()["required_by"],
    )
    submitted_required_by = datetime.fromisoformat(
        required_by.replace("Z", "+00:00"),
    )

    assert returned_required_by == submitted_required_by


@pytest.mark.django_db
def test_incident_submission_rejects_invalid_required_by():
    department, category, subcategory, campus = (
        create_incident_setup()
    )

    client = APIClient()

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            category,
            subcategory,
            campus,
            title="Projector problem",
            location="Science Block",
            required_by="not-a-date",
            description="The projector is not working.",
        ),
        format="json",
    )

    assert response.status_code == 400
    assert "required_by" in response.json()


@pytest.mark.django_db
def test_submitted_incident_keeps_selected_category_and_subcategory():
    department, ict_category, selected_subcategory, campus = (
        create_incident_setup(
            department_name="ICT Department",
            category_name="ICT",
            subcategory_name="Laptop Hardware Issue",
            priority="P2",
            sla="4 hours",
        )
    )

    facilities_department = Department.objects.create(
        name="Facilities Department",
    )

    facilities_category = Category.objects.create(
        name="Facilities",
        department=facilities_department,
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
        incident_payload(
            department,
            ict_category,
            selected_subcategory,
            campus,
            title="Laptop mouse is not working",
            location="Science Block",
            description="The laptop mouse stopped working.",
        ),
        format="json",
    )

    assert response.status_code == 201

    incident = Incident.objects.get(
        ticket_number=response.json()["ticket_number"],
    )

    assert incident.department_id == department.id
    assert incident.category_id == ict_category.id
    assert incident.subcategory_id == selected_subcategory.id


@pytest.mark.django_db
def test_incident_submission_derives_department_from_subcategory():
    """The report form only sends a subcategory, so the department is derived.

    The Category field was removed from the frontend form; the department's
    subcategory dropdown now drives everything, which means the backend has to
    resolve the parent category and department from the selected subcategory.
    """

    department, category, subcategory, campus = create_incident_setup()

    client = APIClient()

    payload = incident_payload(
        None,
        category,
        subcategory,
        campus,
    )

    response = client.post(
        "/api/v1/incidents/",
        payload,
        format="json",
    )

    assert response.status_code == 201

    body = response.json()

    assert body["department"] == department.id
    assert body["category"] == category.id
    assert body["subcategory"] == subcategory.id


@pytest.mark.django_db
def test_incident_submission_derives_category_from_subcategory():
    """Sending only a subcategory still resolves the parent category."""

    _, category, subcategory, campus = create_incident_setup()

    client = APIClient()

    payload = incident_payload(
        None,
        category,
        subcategory,
        campus,
    )

    payload.pop("category")

    response = client.post(
        "/api/v1/incidents/",
        payload,
        format="json",
    )

    assert response.status_code == 201

    incident = Incident.objects.get(
        ticket_number=response.json()["ticket_number"],
    )

    assert incident.category_id == category.id


@pytest.mark.django_db
def test_incident_submission_rejects_subcategory_without_department():
    """A subcategory whose category has no department cannot be routed."""

    department, category, subcategory, campus = create_incident_setup()

    category.department = None
    category.save(update_fields=["department"])

    client = APIClient()

    payload = incident_payload(
        None,
        category,
        subcategory,
        campus,
    )

    response = client.post(
        "/api/v1/incidents/",
        payload,
        format="json",
    )

    assert response.status_code == 400
    assert "department" in response.json()["detail"]


@pytest.mark.django_db
def test_incident_submission_rejects_category_from_another_department():
    department, _, _, campus = create_incident_setup()

    other_department = Department.objects.create(
        name="Facilities Department",
    )

    other_category = Category.objects.create(
        name="Facilities Management",
        department=other_department,
    )

    other_subcategory = Subcategory.objects.create(
        category=other_category,
        name="Routine Maintenance/Repair",
        priority="P3",
        sla="24–48 hours",
    )

    client = APIClient()

    response = client.post(
        "/api/v1/incidents/",
        incident_payload(
            department,
            other_category,
            other_subcategory,
            campus,
        ),
        format="json",
    )

    assert response.status_code == 400
    assert (
        "department" in response.json()["detail"].lower()
        or "category" in response.json()["detail"].lower()
    )

@pytest.mark.django_db
def test_incident_is_routed_to_destination_campus_by_category_rule():
    department, category, subcategory, campus = create_incident_setup()
    destination = Campus.objects.create(name="Kibuli", location="Kampala")
    RoutingRule.objects.create(
        ticket_type="INCIDENT",
        category=category,
        destination_campus=destination,
    )

    response = APIClient().post(
        "/api/v1/incidents/",
        incident_payload(department, category, subcategory, campus),
        format="json",
    )

    assert response.status_code == 201
    assert Incident.objects.get().campus_id == destination.pk


@pytest.mark.django_db
def test_incident_stays_in_source_campus_when_no_rule_matches():
    department, category, subcategory, campus = create_incident_setup()

    response = APIClient().post(
        "/api/v1/incidents/",
        incident_payload(department, category, subcategory, campus),
        format="json",
    )

    assert response.status_code == 201
    assert Incident.objects.get().campus_id == campus.pk


@pytest.mark.django_db
def test_incident_uses_default_rule_when_no_specific_rule_matches():
    department, category, subcategory, campus = create_incident_setup()
    fallback = Campus.objects.create(name="Fallback", location="Kampala")
    RoutingRule.objects.create(
        ticket_type="INCIDENT",
        is_default=True,
        destination_campus=fallback,
    )

    response = APIClient().post(
        "/api/v1/incidents/",
        incident_payload(department, category, subcategory, campus),
        format="json",
    )

    assert response.status_code == 201
    assert Incident.objects.get().campus_id == fallback.pk


@pytest.mark.django_db
def test_incident_ignores_inactive_routing_rules():
    department, category, subcategory, campus = create_incident_setup()
    destination = Campus.objects.create(name="Kibuli", location="Kampala")
    RoutingRule.objects.create(
        ticket_type="INCIDENT",
        category=category,
        destination_campus=destination,
        is_active=False,
    )

    response = APIClient().post(
        "/api/v1/incidents/",
        incident_payload(department, category, subcategory, campus),
        format="json",
    )

    assert response.status_code == 201
    assert Incident.objects.get().campus_id == campus.pk
