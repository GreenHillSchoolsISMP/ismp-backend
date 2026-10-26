import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.models import ServiceRequest, ServiceRequestAttachment

HISTORY_URL = "/api/v1/service-requests/"


def make_request(user, number):
    return ServiceRequest.objects.create(
        ticketNumber=number,
        ticket_type="SERVICE",
        requester=user,
        category="General",
        description="Attachment count test",
        reportedBy="Count Test User",
    )


def add_attachment(ticket, name="badge.png"):
    return ServiceRequestAttachment.objects.create(
        ticket=ticket,
        file=f"service-request-evidence/{name}",
        original_name=name,
        content_type="image/png",
        size=70,
    )


def list_rows(user):
    client = APIClient()
    client.force_authenticate(user=user)
    response = client.get(HISTORY_URL)
    assert response.status_code == 200
    return {row["ticketNumber"]: row for row in response.data["results"]}


@pytest.mark.django_db
def test_history_list_reports_the_attachment_count():
    user = User.objects.create_user(username="count_user", password="x")
    with_file = make_request(user, "REQ-COUNT-0001")
    make_request(user, "REQ-COUNT-0002")
    add_attachment(with_file)

    rows = list_rows(user)

    assert rows["REQ-COUNT-0001"]["attachment_count"] == 1
    assert rows["REQ-COUNT-0002"]["attachment_count"] == 0


@pytest.mark.django_db
def test_details_endpoint_reports_the_attachment_count():
    user = User.objects.create_user(username="detail_user", password="x")
    ticket = make_request(user, "REQ-COUNT-0003")
    add_attachment(ticket)
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get(f"{HISTORY_URL}REQ-COUNT-0003/")

    assert response.status_code == 200
    assert response.data["attachment_count"] == 1


@pytest.mark.django_db
def test_ticket_list_reports_the_attachment_count():
    user = User.objects.create_user(username="ticket_list_user", password="x")
    with_file = make_request(user, "REQ-COUNT-0101")
    make_request(user, "REQ-COUNT-0102")
    add_attachment(with_file)
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get("/api/v1/tickets/")

    assert response.status_code == 200
    rows = {row["id"]: row for row in response.data["results"]}
    assert rows["REQ-COUNT-0101"]["attachment_count"] == 1
    assert rows["REQ-COUNT-0102"]["attachment_count"] == 0


@pytest.mark.django_db
def test_ticket_list_reports_the_attachment_count_for_incidents():
    from ismp.models import (
        Campus,
        Category,
        Incident,
        IncidentAttachment,
        Subcategory,
    )

    user = User.objects.create_user(username="incident_list_user", password="x")
    campus = Campus.objects.create(name="Count Campus", location="Kampala")
    category = Category.objects.create(name="Count category")
    subcategory = Subcategory.objects.create(
        category=category,
        name="Count subcategory",
        priority="P3",
        sla="4 hours",
    )

    def make_incident(number):
        return Incident.objects.create(
            requester=user,
            category=category,
            subcategory=subcategory,
            campus=campus,
            title="Count incident",
            location="Block A",
            description="Test",
            priority="P3",
            sla="4 hours",
            ticket_number=number,
        )

    with_file = make_incident("INC-COUNT-0001")
    make_incident("INC-COUNT-0002")
    IncidentAttachment.objects.create(
        incident=with_file,
        file="incident-evidence/photo.png",
        original_name="photo.png",
        content_type="image/png",
        size=70,
    )
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get("/api/v1/tickets/")

    assert response.status_code == 200
    rows = {row["id"]: row for row in response.data["results"]}
    assert rows["INC-COUNT-0001"]["attachment_count"] == 1
    assert rows["INC-COUNT-0002"]["attachment_count"] == 0
