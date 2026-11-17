import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ServiceRequest,
    Subcategory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def catalogue():
    department = Department.objects.create(name="TB ICT")
    category = Category.objects.create(department=department, name="TB cat")
    subcategory = Subcategory.objects.create(
        category=category, name="TB sub", priority="P3", sla="24 hours"
    )
    campus = Campus.objects.create(name="TB Kibuli")
    return department, category, subcategory, campus


def make_user(username):
    return get_user_model().objects.create(username=username)


def make_incident(catalogue, number, requester=None):
    department, category, subcategory, campus = catalogue
    return Incident.objects.create(
        requester=requester,
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Broken projector",
        location="Room 1",
        description="Dead",
        priority="P3",
        sla="24 hours",
        ticket_number=number,
    )


def make_service_request(catalogue, requester=None):
    department, _, _, campus = catalogue
    return ServiceRequest.objects.create(
        ticket_type="SERVICE",
        requester=requester,
        department=department,
        campus=campus,
        category="Software request",
        title="Install software",
        description="Please install",
        reportedBy="Requester",
        status="SUBMITTED",
    )


def act(client, number, action):
    return client.post(f"/api/v1/tickets/{number}/{action}/")


def client_for(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def test_owner_can_bin_and_restore_their_incident(catalogue):
    owner = make_user("tb-owner")
    incident = make_incident(catalogue, "TB-INC-1", requester=owner)
    client = client_for(owner)

    binned = act(client, "TB-INC-1", "delete")
    assert binned.status_code == 200
    assert binned.data["deletedAt"] is not None
    incident.refresh_from_db()
    assert incident.deleted_at is not None

    restored = act(client, "TB-INC-1", "restore")
    assert restored.status_code == 200
    assert restored.data["deletedAt"] is None
    incident.refresh_from_db()
    assert incident.deleted_at is None


def test_owner_can_bin_and_restore_their_service_request(catalogue):
    owner = make_user("tb-owner")
    service_request = make_service_request(catalogue, requester=owner)
    number = service_request.ticketNumber
    client = client_for(owner)

    assert act(client, number, "delete").status_code == 200
    service_request.refresh_from_db()
    assert service_request.deleted_at is not None

    assert act(client, number, "restore").status_code == 200
    service_request.refresh_from_db()
    assert service_request.deleted_at is None


def test_user_cannot_bin_someone_elses_incident(catalogue):
    owner = make_user("tb-owner")
    stranger = make_user("tb-stranger")
    incident = make_incident(catalogue, "TB-INC-2", requester=owner)

    response = act(client_for(stranger), "TB-INC-2", "delete")

    assert response.status_code == 404
    incident.refresh_from_db()
    assert incident.deleted_at is None


def test_user_cannot_bin_someone_elses_service_request(catalogue):
    owner = make_user("tb-owner")
    stranger = make_user("tb-stranger")
    service_request = make_service_request(catalogue, requester=owner)

    response = act(
        client_for(stranger), service_request.ticketNumber, "delete"
    )

    assert response.status_code == 404
    service_request.refresh_from_db()
    assert service_request.deleted_at is None


def test_user_cannot_restore_someone_elses_binned_ticket(catalogue):
    from django.utils import timezone

    owner = make_user("tb-owner")
    stranger = make_user("tb-stranger")
    incident = make_incident(catalogue, "TB-INC-3", requester=owner)
    Incident.objects.filter(pk=incident.pk).update(deleted_at=timezone.now())

    response = act(client_for(stranger), "TB-INC-3", "restore")

    assert response.status_code == 404
    incident.refresh_from_db()
    assert incident.deleted_at is not None


def test_nobody_signed_in_cannot_bin_a_ticket_with_no_owner(catalogue):
    incident = make_incident(catalogue, "TB-INC-4", requester=None)

    response = act(APIClient(), "TB-INC-4", "delete")

    assert response.status_code in (401, 403)
    incident.refresh_from_db()
    assert incident.deleted_at is None


def test_nobody_signed_in_cannot_bin_a_ticket_owned_by_someone(catalogue):
    owner = make_user("tb-owner")
    incident = make_incident(catalogue, "TB-INC-5", requester=owner)

    response = act(APIClient(), "TB-INC-5", "delete")

    assert response.status_code in (401, 403)
    incident.refresh_from_db()
    assert incident.deleted_at is None


def test_unknown_ticket_number_is_not_found(catalogue):
    response = act(client_for(make_user("tb-owner")), "TB-NOPE", "delete")

    assert response.status_code == 404
    assert response.data == {"detail": "Ticket not found."}


def test_unsupported_action_is_rejected(catalogue):
    owner = make_user("tb-owner")
    make_incident(catalogue, "TB-INC-6", requester=owner)

    response = act(client_for(owner), "TB-INC-6", "archive")

    assert response.status_code == 400