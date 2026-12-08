"""Is the item on a booking form free? Confirmed bookings block; waiting requests only warn."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from ismp.models import (
    Campus,
    Department,
    Resource,
    ResourceAllocation,
    Service,
    ServiceCategory,
    ServiceRequest,
)
from ismp.resource_allocation import reserve
from ismp.tests.signed_in import signed_in_client

pytestmark = pytest.mark.django_db

BASE = (timezone.now() + timedelta(days=5)).replace(hour=6, minute=0, second=0, microsecond=0)


def at(hours=0, minutes=0):
    return BASE + timedelta(hours=hours, minutes=minutes)


def local(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%dT%H:%M")


def bus_details(start, end, bus="Large bus"):
    return {
        "which_bus": bus,
        "destination": "Jinja",
        "departure": local(start),
        "return": local(end),
        "number_of_passengers": 30,
    }


@pytest.fixture
def world():
    transport = Department.objects.create(name="Transport")
    campus = Campus.objects.create(name="International")
    category = ServiceCategory.objects.create(name="Trips")
    service = Service.objects.create(
        name="School bus booking for field trip or sport fixture",
        description="Book a bus.",
        category=category,
        department=transport,
        approval_person="Coordinator",
        fulfilment_target="3 days",
        form_fields=[
            {"key": "which_bus", "label": "Which bus", "type": "select", "required": True,
             "options": ["Large bus", "Mini bus", "Coaster"]},
            {"key": "destination", "label": "Destination", "type": "text", "required": True},
            {"key": "departure", "label": "Departure", "type": "datetime-local", "required": True},
            {"key": "return", "label": "Return", "type": "datetime-local", "required": True},
            {"key": "number_of_passengers", "label": "Number of passengers", "type": "number", "required": True,
             "min": 1},
        ],
    )
    buses = {
        name: Resource.objects.create(
            name=name, resource_type=Resource.TYPE_VEHICLE, department=transport, campus=campus,
            total_quantity=1, is_bookable=True,
        )
        for name in ("Large bus", "Mini bus", "Coaster")
    }
    owner = get_user_model().objects.create_user("owner", password="pass12345")
    return type("World", (), {"transport": transport, "campus": campus, "service": service, "buses": buses,
                              "owner": owner})


def book(world, bus, start, end):
    """A confirmed booking: the allocation an approval makes."""
    ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE", status="IN_PROGRESS", ticketNumber=f"REQ-HELD-{ServiceRequest.objects.count() + 1}",
        department=world.transport, campus=world.campus, category="Transport", title="Trip", description="x",
        reportedBy="x", approved_at=timezone.now(), service_details=bus_details(start, end, bus.name),
    )
    return reserve(bus, ticket, world.owner, 1, start, end)


def ask(world, start, end, bus="Large bus"):
    response = signed_in_client().post(
        "/api/v1/resources/availability/",
        {
            "service": world.service.pk,
            "campus": world.campus.pk,
            "title": "Class field trip",
            "details": bus_details(start, end, bus),
        },
        format="json",
    )
    assert response.status_code == 200, response.data
    return response.data


def submit(world, start, end, bus="Large bus"):
    return signed_in_client().post(
        "/api/v1/services/",
        {
            "campus": world.campus.pk,
            "service": world.service.pk,
            "category": "Transport",
            "title": "Class field trip",
            "description": "A geography trip.",
            "reportedBy": "Test User",
            "service_location": "Campus",
            "urgency": "MEDIUM",
            "business_justification": "A school trip.",
            "service_details": bus_details(start, end, bus),
        },
        format="json",
    )


def test_a_bus_nobody_holds_is_free(world):
    answer = ask(world, at(0), at(8))

    assert answer["checked"] is True
    assert answer["status"] == "free"


def test_a_taken_bus_says_when_it_is_booked_and_when_it_is_next_free(world):
    book(world, world.buses["Large bus"], at(0), at(8))

    answer = ask(world, at(2), at(5))

    assert answer["status"] == "taken"
    assert "Large bus is already booked from" in answer["message"]
    assert "It is next free from" in answer["message"]
    # Setup time after the booking ends is kept clear, so the next free moment is later than 2:00 PM.
    assert answer["next_free"] > answer["booked_until"]
    assert "Jinja" not in answer["message"]


def test_the_setup_time_after_a_booking_counts_as_taken(world):
    book(world, world.buses["Large bus"], at(0), at(8))

    inside_setup = ask(world, at(8, 10), at(10))
    after_setup = ask(world, at(8, 30), at(10))

    assert inside_setup["status"] == "taken"
    assert after_setup["status"] == "free"


def test_another_bus_at_the_same_time_is_free(world):
    book(world, world.buses["Large bus"], at(0), at(8))

    assert ask(world, at(2), at(5), bus="Coaster")["status"] == "free"


def test_a_bus_with_more_units_is_taken_only_when_all_are_held(world):
    large = world.buses["Large bus"]
    large.total_quantity = 2
    large.save()
    book(world, large, at(0), at(8))

    assert ask(world, at(2), at(5))["status"] == "free"
    book(world, large, at(1), at(7))
    assert ask(world, at(2), at(5))["status"] == "taken"


def test_a_cancelled_booking_frees_the_bus(world):
    held = book(world, world.buses["Large bus"], at(0), at(8))
    assert ask(world, at(2), at(5))["status"] == "taken"

    held.status = ResourceAllocation.STATUS_RELEASED
    held.save()

    assert ask(world, at(2), at(5))["status"] == "free"


def test_a_request_nobody_has_answered_does_not_block_but_warns(world):
    waiting = ServiceRequest.objects.create(
        ticket_type="SERVICE", status="OPEN", ticketNumber="REQ-WAIT-1", department=world.transport,
        campus=world.campus, category="Transport", title="Away match", description="x", reportedBy="x",
        service_details=bus_details(at(1), at(6)),
    )

    answer = ask(world, at(2), at(5))

    assert waiting.approved_at is None
    assert answer["status"] == "waiting"
    assert answer["waiting"] == 1
    assert "first approved, first served" in answer["message"]
    assert submit(world, at(2), at(5)).status_code == 201


def test_a_bus_that_is_not_on_the_register_is_not_checked(world):
    Resource.objects.filter(name="Coaster").delete()

    answer = ask(world, at(2), at(5), bus="Coaster")

    assert answer["checked"] is False and answer["status"] == "free"


def test_a_form_with_no_times_is_not_checked(world):
    response = signed_in_client().post(
        "/api/v1/resources/availability/",
        {"service": world.service.pk, "campus": world.campus.pk, "details": {"which_bus": "Large bus"}},
        format="json",
    )

    assert response.data["checked"] is False


def test_sending_a_request_for_a_taken_bus_is_refused_with_the_same_message(world):
    book(world, world.buses["Large bus"], at(0), at(8))

    response = submit(world, at(2), at(5))

    assert response.status_code == 400
    message = response.data["service_details"]["which_bus"][0]
    assert message == ask(world, at(2), at(5))["message"]
    assert not ServiceRequest.objects.filter(title="Class field trip").exists()


def test_sending_a_request_for_a_free_bus_still_works(world):
    book(world, world.buses["Large bus"], at(0), at(8))

    assert submit(world, at(2), at(5), bus="Coaster").status_code == 201


def test_the_approve_dialog_lists_the_other_requests_waiting_for_the_same_bus(world):
    from django.urls import reverse
    from rest_framework.test import APIClient

    from ismp.models import UserProfile

    officer = get_user_model().objects.create_user("officer", password="pass12345")
    UserProfile.objects.create(
        user=officer, role="Campus Action Officer", campus=world.campus, department=world.transport,
        full_name="Officer",
    )

    def waiting(number, title, start, end):
        return ServiceRequest.objects.create(
            ticket_type="SERVICE", status="IN_PROGRESS", ticketNumber=number, department=world.transport,
            campus=world.campus, category="Transport", title=title, description="x", reportedBy="x",
            assigned_to=officer, accepted_at=timezone.now(), service_details=bus_details(start, end),
        )

    mine = waiting("REQ-MINE-1", "Class field trip", at(0), at(8))
    waiting("REQ-OTHER-2", "Away match", at(2), at(6))
    waiting("REQ-LATER-3", "Next week", at(48), at(56))
    client = APIClient()
    client.force_authenticate(officer)

    options = client.get(reverse("ticket-resource-options", args=[mine.ticketNumber])).data

    large = next(item for item in options["resources"] if item["name"] == "Large bus")
    coaster = next(item for item in options["resources"] if item["name"] == "Coaster")
    assert [item["ticket_number"] for item in large["waiting"]] == ["REQ-OTHER-2"]
    assert large["waiting"][0]["title"] == "Away match"
    assert coaster["waiting"] == []


def test_a_requester_sees_why_their_request_was_declined(world):
    from rest_framework.test import APIClient

    ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE", status="CLOSED", ticketNumber="REQ-DECL-1", department=world.transport,
        campus=world.campus, category="Transport", title="Trip", description="x", reportedBy="x",
        requester=world.owner, declined_at=timezone.now(), decline_reason="The bus is booked that day.",
    )
    client = APIClient()
    client.force_authenticate(world.owner)

    response = client.get(f"/api/v1/service-requests/{ticket.ticketNumber}/")

    assert response.status_code == 200, response.data
    assert response.data["decline_reason"] == "The bus is booked that day."
    assert response.data["declined_at"] is not None


def test_a_request_running_past_the_booking_still_gets_a_next_free_time(world):
    book(world, world.buses["Large bus"], at(0), at(8))

    answer = ask(world, at(4), at(11))

    assert answer["status"] == "taken"
    assert "It is next free from" in answer["message"]
    assert answer["next_free"] > answer["booked_until"]
