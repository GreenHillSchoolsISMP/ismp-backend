"""The campus queue can be limited to incidents or to service requests."""

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_client():
    department = Department.objects.create(name="Kind Dept")
    campus = Campus.objects.create(name="Kind Campus")
    category = Category.objects.create(department=department, name="Kind Cat")
    subcategory = Subcategory.objects.create(
        category=category, name="Kind Sub", priority="P3", sla="24 hours"
    )
    requester = get_user_model().objects.create_user(
        username="kind-requester", password="test-password"
    )

    for number in (1, 2):
        Incident.objects.create(
            department=department,
            category=category,
            subcategory=subcategory,
            campus=campus,
            title=f"Kind incident {number}",
            location="Block A",
            description="x",
            priority="P3",
            sla="24 hours",
            status="OPEN",
            ticket_number=f"INC-KIND-{number:04d}",
        )
        ServiceRequest.objects.create(
            ticketNumber=f"REQ-KIND-{number:04d}",
            ticket_type="SERVICE",
            requester=requester,
            department=department,
            campus=campus,
            category="Transport",
            title=f"Kind request {number}",
            service_location="Main reception",
            description="Please help.",
            urgency="HIGH",
            status="OPEN",
            reportedBy=requester.username,
        )

    admin = get_user_model().objects.create_user(
        username="kind-admin", password="test-password"
    )
    UserProfile.objects.create(user=admin, role="Administrator")
    client = APIClient()
    client.force_authenticate(admin)
    return client


def queue(client, **params):
    return client.get(reverse("campus-queue"), params)


def kinds(response):
    return {row["kind"] for row in response.json()["results"]}


def test_without_a_kind_both_come_back(admin_client):
    body = queue(admin_client).json()

    assert body["count"] == 4
    assert kinds(queue(admin_client)) == {"incident", "service"}


def test_kind_incident_returns_only_incidents(admin_client):
    response = queue(admin_client, kind="incident")

    assert response.json()["count"] == 2
    assert kinds(response) == {"incident"}


def test_kind_service_returns_only_service_requests(admin_client):
    response = queue(admin_client, kind="service")

    assert response.json()["count"] == 2
    assert kinds(response) == {"service"}


def test_the_kind_is_not_case_sensitive(admin_client):
    assert queue(admin_client, kind="SERVICE").json()["count"] == 2


def test_kind_works_together_with_paging(admin_client):
    body = queue(admin_client, kind="service", page_size=1).json()

    assert body["count"] == 2
    assert body["total_pages"] == 2
    assert len(body["results"]) == 1
    assert kinds(queue(admin_client, kind="service", page_size=1)) == {"service"}


def test_an_unknown_kind_is_refused(admin_client):
    assert queue(admin_client, kind="ticket").status_code == 400

# --- What the requester answered, so a request can be read in the queue -----


def _request_with_answers(answers, form_fields):
    from ismp.models import Service

    department = Department.objects.get(name="Kind Dept")
    campus = Campus.objects.get(name="Kind Campus")
    requester = get_user_model().objects.get(username="kind-requester")
    service = Service.objects.create(
        department=department,
        name="Kind borrow service",
        description="x",
        approval_person="x",
        fulfilment_target="x",
        form_fields=form_fields,
    )
    return ServiceRequest.objects.create(
        ticketNumber="REQ-KIND-ANS-1",
        ticket_type="SERVICE",
        requester=requester,
        department=department,
        campus=campus,
        service=service,
        category="Kind Dept",
        title="Chairs for a lesson",
        description="Please help.",
        urgency="HIGH",
        status="OPEN",
        reportedBy=requester.username,
        service_details=answers,
    )


def test_a_service_request_carries_its_answers_in_the_question_order(admin_client):
    _request_with_answers(
        {
            "purpose": "Practical lesson",
            "quantity": 24,
            "items": ["Chairs", "Tables"],
            "bring_back": True,
            "skipped": "",
        },
        [
            {"key": "quantity", "label": "Quantity", "type": "number"},
            {"key": "items", "label": "Items", "type": "multiselect"},
            {"key": "purpose", "label": "Purpose", "type": "text"},
            {"key": "bring_back", "label": "Return them", "type": "select"},
            {"key": "skipped", "label": "Skipped", "type": "text"},
        ],
    )

    rows = {
        row["ticket_number"]: row
        for row in queue(admin_client, kind="service").json()["results"]
    }
    details = rows["REQ-KIND-ANS-1"]["details"]

    assert [d["label"] for d in details] == ["Quantity", "Items", "Purpose", "Return them"]
    assert [d["value"] for d in details] == ["24", "Chairs, Tables", "Practical lesson", "Yes"]
    assert details[0]["type"] == "number"
    assert details[0]["key"] == "quantity"


def test_a_request_with_no_answers_has_no_details(admin_client):
    for row in queue(admin_client, kind="service").json()["results"]:
        assert row["details"] == []


def test_incidents_have_an_empty_details_list(admin_client):
    # An incident has no service form, but the two kinds share one shape.
    rows = queue(admin_client, kind="incident").json()["results"]
    assert rows
    assert all(row["details"] == [] for row in rows)
