"""The requester's ticket page says who is handling a service request."""

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import Campus, Department, ServiceRequest, UserProfile

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    User = get_user_model()
    dept = Department.objects.create(name="Transport")
    campus = Campus.objects.create(name="International")
    officer = User.objects.create_user("proscovia", email="p@example.com", password="x")
    UserProfile.objects.create(
        user=officer, role="Campus Action Officer", campus=campus, department=dept, full_name="Proscovia Nakato"
    )
    requester = User.objects.create_user("belinda", email="b@example.com", password="x")
    other = User.objects.create_user("someone", email="s@example.com", password="x")
    return type("World", (), {"dept": dept, "campus": campus, "officer": officer, "requester": requester, "other": other})


def make(world, **extra):
    fields = {
        "ticket_type": "SERVICE", "status": "IN_PROGRESS", "ticketNumber": "REQ-ASG-0001",
        "requester": world.requester, "department": world.dept, "campus": world.campus,
        "category": "Transport", "title": "Class field trip", "description": "x", "reportedBy": "belinda",
        "assigned_to": world.officer, "accepted_at": timezone.now(),
    }
    fields.update(extra)
    return ServiceRequest.objects.create(**fields)


def detail(user, ticket):
    client = APIClient()
    client.force_authenticate(user)
    return client.get(f"/api/v1/service-requests/{ticket.ticketNumber}/")


def test_the_requester_sees_who_is_handling_their_request(world):
    response = detail(world.requester, make(world))

    assert response.status_code == 200, response.data
    assert response.data["is_assigned"] is True
    assert response.data["assigned_to_name"] == "Proscovia Nakato"


def test_the_officer_stays_named_after_the_work_is_done(world):
    ticket = make(world, status="RESOLVED", resolved_at=timezone.now())

    response = detail(world.requester, ticket)

    assert response.data["assigned_to_name"] == "Proscovia Nakato"


def test_a_request_nobody_has_picked_up_says_so(world):
    response = detail(world.requester, make(world, assigned_to=None, accepted_at=None))

    assert response.data["is_assigned"] is False
    assert response.data["assigned_to_name"] is None


def test_a_request_only_tagged_by_auto_assignment_is_not_yet_assigned(world):
    response = detail(world.requester, make(world, auto_assigned=True, accepted_at=None))

    assert response.data["is_assigned"] is False
    assert response.data["assigned_to_name"] is None


def test_someone_else_cannot_read_the_request(world):
    assert detail(world.other, make(world)).status_code == 404
