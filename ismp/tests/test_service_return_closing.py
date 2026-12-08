"""A borrowed item closes its request when it comes back. Other services wait for the requester."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Department,
    Resource,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.resource_allocation import reserve
from ismp.ticket_closure_info import closed_by

pytestmark = pytest.mark.django_db

START = (timezone.now() + timedelta(days=5)).replace(hour=6, minute=0, second=0, microsecond=0)
END = START + timedelta(hours=16)


@pytest.fixture(autouse=True)
def inline_mail(monkeypatch, settings):
    monkeypatch.setattr("ismp.requester_email._dispatch", lambda job, *args: job(*args))
    settings.ISMP_PUBLIC_URL = "https://app.example.test"
    settings.ISMP_STATUS_EMAILS = True


@pytest.fixture
def world():
    User = get_user_model()
    transport = Department.objects.create(name="Transport")
    campus = Campus.objects.create(name="International")
    officer = User.objects.create_user("officer", password="pass12345")
    UserProfile.objects.create(
        user=officer, role="Campus Action Officer", campus=campus, department=transport,
        full_name="Officer",
    )
    requester = User.objects.create_user("belinda", email="belinda@example.com", password="pass12345")
    bus = Resource.objects.create(
        name="Large bus", resource_type=Resource.TYPE_VEHICLE, department=transport, campus=campus,
        total_quantity=1, is_bookable=False,
    )
    client = APIClient()
    client.force_authenticate(officer)
    return type("World", (), {
        "transport": transport, "campus": campus, "officer": officer, "requester": requester,
        "bus": bus, "client": client,
    })


def approved_request(world, number="REQ-RET-0001", with_bus=True):
    ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE", status="IN_PROGRESS", ticketNumber=number, requester=world.requester,
        department=world.transport, campus=world.campus, category="Transport", title="Class field trip",
        description="x", reportedBy="belinda", assigned_to=world.officer, accepted_at=timezone.now(),
        approved_at=timezone.now(), approved_by=world.officer,
    )
    if with_bus:
        reserve(world.bus, ticket, world.officer, 1, START, END)
    return ticket


def act(world, ticket, action, **payload):
    url = reverse("ticket-lifecycle", args=[ticket.ticketNumber])
    return world.client.post(url, {"action": action, **payload}, format="json")


def test_a_returned_item_closes_the_request_with_it(world, django_capture_on_commit_callbacks):
    ticket = approved_request(world)
    act(world, ticket, "provide")

    with django_capture_on_commit_callbacks(execute=True):
        response = act(world, ticket, "complete", summary="Large bus back after the trip.", condition="good")

    assert response.status_code == 200, response.data
    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"
    assert ticket.closed_at is not None
    assert response.data["lifecycle"] == "completed"
    assert response.data["awaiting_confirmation"] is False
    assert TicketAuditEntry.objects.filter(
        service_request=ticket, action=TicketAuditEntry.ACTION_CLOSED_AT_RETURN
    ).exists()
    assert closed_by("service", ticket) == "return"


def test_a_request_with_nothing_lent_still_waits_for_the_requester(world):
    ticket = approved_request(world, with_bus=False)

    response = act(world, ticket, "complete", summary="Wi-Fi set up and tested.")

    assert response.status_code == 200, response.data
    ticket.refresh_from_db()
    assert ticket.status == "RESOLVED"
    assert response.data["awaiting_confirmation"] is True
    assert not TicketAuditEntry.objects.filter(
        service_request=ticket, action=TicketAuditEntry.ACTION_CLOSED_AT_RETURN
    ).exists()


def test_handing_over_a_lent_item_emails_what_it_is_and_when_to_bring_it_back(
    world, django_capture_on_commit_callbacks
):
    ticket = approved_request(world)

    with django_capture_on_commit_callbacks(execute=True):
        act(world, ticket, "provide")

    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == f"{ticket.ticketNumber}: Provided"
    page = mail.outbox[0].alternatives[0][0]
    quantity = ticket.allocations.get().quantity
    assert "Your request is ready." in page
    assert f"{quantity} × Large bus" in page
    assert "Please bring back what you borrowed by" in page


def test_nothing_lent_means_no_handover_email(world, django_capture_on_commit_callbacks):
    ticket = approved_request(world, with_bus=False)

    with django_capture_on_commit_callbacks(execute=True):
        act(world, ticket, "provide")

    assert mail.outbox == []


def test_the_return_sends_one_thank_you_and_no_confirm_email(world, django_capture_on_commit_callbacks):
    ticket = approved_request(world)
    with django_capture_on_commit_callbacks(execute=True):
        act(world, ticket, "provide")
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        act(world, ticket, "complete", summary="Large bus back after the trip.", condition="good")

    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == f"{ticket.ticketNumber}: Returned"
    page = mail.outbox[0].alternatives[0][0]
    assert "Your return has been recorded." in page
    assert "Nothing more is needed." in page
    assert "What came back." in page and "Large bus back after the trip." in page
    assert "Rate this service" not in page
    assert "/rate/" not in page
    assert "Confirm your" not in page


def test_the_requester_can_still_rate_a_service_closed_at_return(world):
    ticket = approved_request(world)
    act(world, ticket, "provide")
    act(world, ticket, "complete", summary="Large bus back after the trip.", condition="good")

    requester = APIClient()
    requester.force_authenticate(world.requester)
    response = requester.post(
        f"/api/v1/tickets/{ticket.ticketNumber}/feedback/", {"rating": 5}, format="json"
    )

    assert response.status_code in (200, 201), response.data


def test_a_booked_room_gets_booking_wording_not_loan_wording(world, django_capture_on_commit_callbacks):
    world.bus.name = "Computer Lab 1"
    world.bus.resource_type = Resource.TYPE_VENUE
    world.bus.is_bookable = True
    world.bus.save()
    ticket = approved_request(world)

    with django_capture_on_commit_callbacks(execute=True):
        act(world, ticket, "provide")
    page = mail.outbox[0].alternatives[0][0]
    assert "Your booking is ready." in page
    assert "has booked Computer Lab 1 for you from" in page
    assert "bring back" not in page
    assert "1 ×" not in page
    assert "What came back" not in page

    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        act(world, ticket, "complete", summary="The lab was used for the class.", condition="good")
    page = mail.outbox[0].alternatives[0][0]
    assert "Your booking is complete." in page
    assert "Your return has been recorded" not in page


def test_a_booked_room_can_be_completed_without_a_condition(world):
    world.bus.resource_type = Resource.TYPE_VENUE
    world.bus.is_bookable = True
    world.bus.save()
    ticket = approved_request(world)
    act(world, ticket, "provide")

    response = act(world, ticket, "complete", summary="The lab was used for the class.")

    assert response.status_code == 200, response.data
    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"


def test_a_lent_item_still_needs_a_condition(world):
    world.bus.is_bookable = False
    world.bus.save()
    ticket = approved_request(world)
    act(world, ticket, "provide")

    response = act(world, ticket, "complete", summary="Large bus back after the trip.")

    assert response.status_code == 400


def test_a_booked_vehicle_still_needs_a_condition(world):
    world.bus.is_bookable = True
    world.bus.resource_type = Resource.TYPE_VEHICLE
    world.bus.save()
    ticket = approved_request(world)
    act(world, ticket, "provide")

    response = act(world, ticket, "complete", summary="Large bus back after the trip.")

    assert response.status_code == 400


def test_a_booked_vehicle_gets_vehicle_wording_at_handover(world, django_capture_on_commit_callbacks):
    world.bus.is_bookable = True
    world.bus.resource_type = Resource.TYPE_VEHICLE
    world.bus.save()
    ticket = approved_request(world)

    with django_capture_on_commit_callbacks(execute=True):
        act(world, ticket, "provide")

    page = mail.outbox[0].alternatives[0][0]
    assert "Your vehicle is ready." in page
    assert "Large bus ready for your trip" in page
    assert "what you borrowed" not in page
