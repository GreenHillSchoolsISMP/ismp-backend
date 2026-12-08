"""Bookings and the calendar: clashes, setup time, who may book and cancel."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Department,
    Resource,
    ResourceAllocation,
    SchedulingRule,
    ServiceRequest,
    UserProfile,
)
from ismp.resource_allocation import (
    DEFAULT_BUFFER,
    effective_buffers,
    has_window,
    requested_window,
    suggest_resource,
    windows_clash,
)

pytestmark = pytest.mark.django_db

User = get_user_model()
BASE = (timezone.now() + timedelta(days=3)).replace(hour=10, minute=0, second=0, microsecond=0)
MIN = timedelta(minutes=1)


def at(hours=0, minutes=0):
    return BASE + timedelta(hours=hours, minutes=minutes)


def iso(moment):
    return moment.isoformat()


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department, full_name=username.title()
    )
    return user


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def world():
    facilities = Department.objects.create(name="Facilities Management")
    ict = Department.objects.create(name="ICT")
    kibuli = Campus.objects.create(name="Kibuli")
    buwaate = Campus.objects.create(name="Buwaate")
    hall = Resource.objects.create(
        name="Assembly hall", resource_type=Resource.TYPE_VENUE, department=facilities,
        campus=kibuli, total_quantity=1, is_bookable=True,
    )
    return type(
        "World",
        (),
        {
            "facilities": facilities,
            "ict": ict,
            "kibuli": kibuli,
            "buwaate": buwaate,
            "hall": hall,
            "requester": make_user("requester", "Staff"),
            "officer": make_user("officer", "Campus Action Officer", kibuli, facilities),
            "other_officer": make_user("officer2", "Campus Action Officer", kibuli, facilities),
            "supervisor": make_user("super", "Department Supervisor", kibuli, facilities),
            "head": make_user("head", "Department Head", None, facilities),
            "admin": make_user("admin", "Administrator"),
            "ict_officer": make_user("ictoff", "Campus Action Officer", kibuli, ict),
        },
    )


def book(user, resource, start, end, title="Parents' meeting", **extra):
    return client_for(user).post(
        reverse("booking-create"),
        {"resource": resource.pk, "title": title, "starts_at": iso(start), "ends_at": iso(end), **extra},
        format="json",
    )


def calendar(user, start=None, end=None, **params):
    return client_for(user).get(
        reverse("booking-calendar"),
        {"from": iso(start or at(-48)), "to": iso(end or at(72)), **params},
    )


# ------------------------------------------------------------------ the rule


def window(start, end, before=30, after=30):
    return (start, end, before, after)


def test_two_bookings_apart_by_their_setup_time_do_not_clash():
    first = window(at(0), at(2))
    second = window(at(2, 30), at(4))

    assert not windows_clash(first, second)
    assert not windows_clash(second, first)


def test_one_minute_inside_the_setup_time_is_a_clash():
    first = window(at(0), at(2))
    second = window(at(2, 29), at(4))

    assert windows_clash(first, second)
    assert windows_clash(second, first)


def test_the_two_buffers_are_not_added_together():
    # 30 after and 30 before need a 30 minute gap, not 60.
    assert not windows_clash(window(at(0), at(1), 30, 30), window(at(1, 30), at(2), 30, 30))


def test_the_larger_of_the_two_buffers_sets_the_gap():
    first = window(at(0), at(1), before=0, after=10)
    later = window(at(1, 40), at(2), before=45, after=0)

    assert windows_clash(first, later)
    assert not windows_clash(first, window(at(1, 45), at(2), before=45, after=0))


def test_a_booking_with_no_end_blocks_everything_after_it():
    assert windows_clash(window(at(0), None), window(at(500), at(501)))
    assert not windows_clash(window(at(0), None), window(at(-5), at(-1)))


def test_bookings_that_overlap_clash_whatever_the_buffers():
    assert windows_clash(window(at(0), at(3), 0, 0), window(at(1), at(2), 0, 0))


# ------------------------------------------------------------- setup time


def test_a_resource_borrowed_by_the_piece_has_no_setup_time(world):
    chairs = Resource.objects.create(
        name="Chairs", resource_type=Resource.TYPE_FURNITURE, department=world.facilities,
        campus=world.kibuli, total_quantity=5,
    )

    assert effective_buffers(chairs) == (0, 0)


def test_a_venue_uses_the_default_until_a_rule_says_otherwise(world):
    assert effective_buffers(world.hall) == (DEFAULT_BUFFER, DEFAULT_BUFFER)

    SchedulingRule.objects.create(
        department=world.facilities, buffer_before_minutes=15, buffer_after_minutes=45
    )

    assert effective_buffers(world.hall) == (15, 45)


def test_a_venue_s_own_setting_beats_the_department_rule(world):
    SchedulingRule.objects.create(department=world.facilities, buffer_before_minutes=15, buffer_after_minutes=45)
    world.hall.buffer_before_minutes = 0
    world.hall.save()

    assert effective_buffers(world.hall) == (0, 45)


# ---------------------------------------------------------------- booking


def test_an_officer_books_a_venue_on_the_calendar(world):
    response = book(world.officer, world.hall, at(0), at(2), notes="Bring the stage")

    assert response.status_code == 201, response.data
    data = response.data
    assert data["title"] == "Parents' meeting"
    assert data["source"] == "direct" and data["ticket_number"] == ""
    assert data["booked_by"] == "Officer"
    assert (data["buffer_before_minutes"], data["buffer_after_minutes"]) == (30, 30)
    booking = ResourceAllocation.objects.get()
    assert booking.status == ResourceAllocation.STATUS_RESERVED and booking.quantity == 1
    assert booking.notes == "Bring the stage"


def test_a_booking_keeps_the_setup_time_it_was_made_with(world):
    book(world.head, world.hall, at(0), at(2))

    SchedulingRule.objects.create(department=world.facilities, buffer_before_minutes=0, buffer_after_minutes=0)

    booking = ResourceAllocation.objects.get()
    assert (booking.buffer_before_minutes, booking.buffer_after_minutes) == (30, 30)
    # A new booking uses the new rule, and still has to clear the old one's buffer.
    assert book(world.head, world.hall, at(2, 20), at(3)).status_code == 409
    assert book(world.head, world.hall, at(2, 30), at(3)).status_code == 201


def test_a_clash_is_refused_and_says_who_holds_the_time(world):
    book(world.officer, world.hall, at(0), at(2), title="Staff briefing")

    response = book(world.other_officer, world.hall, at(1), at(3), title="Club showcase")

    assert response.status_code == 409
    assert "already booked" in response.data["detail"]
    assert response.data["can_override"] is False
    assert [c["title"] for c in response.data["clashes"]] == ["Staff briefing"]
    assert ResourceAllocation.objects.count() == 1


def test_a_booking_inside_the_setup_time_is_a_clash_and_one_just_outside_is_not(world):
    book(world.officer, world.hall, at(0), at(2))

    assert book(world.officer, world.hall, at(2, 29), at(4)).status_code == 409
    assert book(world.officer, world.hall, at(2, 30), at(4)).status_code == 201
    assert book(world.officer, world.hall, at(-3), at(-0.5)).status_code == 201


def test_a_head_or_an_administrator_can_book_over_a_clash_with_a_reason(world):
    book(world.officer, world.hall, at(0), at(2))

    for who in (world.head, world.admin):
        refused = book(world_user(world, who), world.hall, at(1), at(3))
        assert refused.status_code == 409 and refused.data["can_override"] is True

    response = book(world.head, world.hall, at(1), at(3), title="Graduation", override_reason="The Chief Guest is coming.")

    assert response.status_code == 201, response.data
    assert response.data["over_capacity"] is True
    assert response.data["override_reason"] == "The Chief Guest is coming."


def world_user(world, user):
    return user


def test_an_officer_or_a_supervisor_cannot_override_a_clash(world):
    book(world.officer, world.hall, at(0), at(2))

    for who in (world.other_officer, world.supervisor):
        response = book(who, world.hall, at(1), at(3), override_reason="Please")
        assert response.status_code == 403


def test_a_venue_with_several_identical_units_takes_that_many_at_once(world):
    rooms = Resource.objects.create(
        name="Conference rooms", resource_type=Resource.TYPE_VENUE, department=world.facilities,
        campus=world.kibuli, total_quantity=2, is_bookable=True,
    )

    assert book(world.officer, rooms, at(0), at(2)).status_code == 201
    assert book(world.officer, rooms, at(1), at(3)).status_code == 201
    assert book(world.officer, rooms, at(1), at(3)).status_code == 409


def test_units_under_repair_cannot_be_booked(world):
    world.hall.under_repair_quantity = 1
    world.hall.save()

    assert book(world.officer, world.hall, at(0), at(2)).status_code == 409


def test_a_booking_needs_a_title_a_real_time_and_a_sensible_length(world):
    assert book(world.officer, world.hall, at(0), at(2), title="  ").status_code == 400
    assert book(world.officer, world.hall, at(2), at(0)).status_code == 400
    assert book(world.officer, world.hall, at(0), at(0)).status_code == 400
    assert book(world.officer, world.hall, timezone.now() - timedelta(days=2), timezone.now() - timedelta(days=1)).status_code == 400
    assert book(world.officer, world.hall, at(0), at(0) + timedelta(days=40)).status_code == 400
    assert ResourceAllocation.objects.count() == 0


def test_only_a_venue_you_can_see_and_that_is_bookable_can_be_booked(world):
    other_campus = Resource.objects.create(
        name="Courtyard", resource_type=Resource.TYPE_VENUE, department=world.facilities,
        campus=world.buwaate, total_quantity=1, is_bookable=True,
    )
    stock = Resource.objects.create(
        name="Chairs", resource_type=Resource.TYPE_FURNITURE, department=world.facilities,
        campus=world.kibuli, total_quantity=40,
    )
    retired = Resource.objects.create(
        name="Old hall", resource_type=Resource.TYPE_VENUE, department=world.facilities,
        campus=world.kibuli, total_quantity=1, is_bookable=True, is_active=False,
    )

    for resource in (other_campus, stock, retired):
        assert book(world.officer, resource, at(0), at(2)).status_code == 400
    # A head sees every campus of their department.
    assert book(world.head, other_campus, at(0), at(2)).status_code == 201
    assert book(world.ict_officer, world.hall, at(0), at(2)).status_code == 400


def test_a_signed_out_visitor_and_plain_staff_cannot_book(world):
    assert APIClient().post(reverse("booking-create"), {}, format="json").status_code in (401, 403)
    assert book(world.requester, world.hall, at(0), at(2)).status_code == 403


# --------------------------------------------------------------- cancelling


def cancel(user, booking, **body):
    return client_for(user).post(reverse("booking-cancel", args=[booking.pk]), body, format="json")


def test_whoever_made_a_booking_can_cancel_it_and_the_time_is_free_again(world):
    made = book(world.officer, world.hall, at(0), at(2))
    booking = ResourceAllocation.objects.get(pk=made.data["id"])

    response = cancel(world.officer, booking, reason="Meeting moved")

    assert response.status_code == 200, response.data
    booking.refresh_from_db()
    assert booking.status == ResourceAllocation.STATUS_RELEASED
    assert booking.return_note == "Meeting moved"
    assert book(world.other_officer, world.hall, at(0), at(2)).status_code == 201


def test_another_officer_cannot_cancel_it_but_a_supervisor_can(world):
    booking = ResourceAllocation.objects.get(pk=book(world.officer, world.hall, at(0), at(2)).data["id"])

    assert cancel(world.other_officer, booking).status_code == 403
    assert cancel(world.supervisor, booking).status_code == 200


def test_a_booking_from_a_request_is_cancelled_by_declining_the_request(world):
    ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE", status="OPEN", ticketNumber="REQ-BOOK-1", requester=world.requester,
        department=world.facilities, campus=world.kibuli, category="Facilities", title="Hall",
        description="x", reportedBy="requester", assigned_to=world.officer, accepted_at=timezone.now(),
    )
    booking = ResourceAllocation.objects.create(
        resource=world.hall, service_request=ticket, ticket_number="REQ-BOOK-1", quantity=1,
        starts_at=at(0), ends_at=at(2), reserved_by=world.officer,
    )

    response = cancel(world.head, booking)

    assert response.status_code == 400
    assert "Decline the request" in response.data["detail"][0]


def test_a_cancelled_booking_cannot_be_cancelled_twice(world):
    booking = ResourceAllocation.objects.get(pk=book(world.officer, world.hall, at(0), at(2)).data["id"])
    cancel(world.officer, booking)

    assert cancel(world.officer, booking).status_code == 400


# ----------------------------------------------------------------- calendar


def test_the_calendar_lists_the_bookings_in_the_range_in_time_order(world):
    book(world.officer, world.hall, at(26), at(28), title="Later")
    book(world.officer, world.hall, at(0), at(2), title="Sooner")
    book(world.officer, world.hall, at(400), at(402), title="Far away")

    data = calendar(world.officer, at(-24), at(72)).data

    assert [b["title"] for b in data["bookings"]] == ["Sooner", "Later"]
    first = data["bookings"][0]
    assert first["resource"] == "Assembly hall" and first["campus"] == "Kibuli"
    assert first["source"] == "direct" and first["status"] == "RESERVED"


def test_the_calendar_leaves_out_cancelled_bookings(world):
    made = book(world.officer, world.hall, at(0), at(2))
    cancel(world.officer, ResourceAllocation.objects.get(pk=made.data["id"]))

    assert calendar(world.officer).data["bookings"] == []


def test_each_role_sees_only_the_venues_it_may(world):
    courtyard = Resource.objects.create(
        name="Courtyard", resource_type=Resource.TYPE_VENUE, department=world.facilities,
        campus=world.buwaate, total_quantity=1, is_bookable=True,
    )
    lab = Resource.objects.create(
        name="ICT lab", resource_type=Resource.TYPE_VENUE, department=world.ict,
        campus=world.kibuli, total_quantity=1, is_bookable=True,
    )
    for resource in (world.hall, courtyard, lab):
        book(world.admin, resource, at(0), at(2), title=resource.name)

    def venues(user):
        return sorted(v["name"] for v in calendar(user).data["venues"])

    assert venues(world.admin) == ["Assembly hall", "Courtyard", "ICT lab"]
    assert venues(world.head) == ["Assembly hall", "Courtyard"]
    assert venues(world.officer) == ["Assembly hall"]
    assert venues(world.supervisor) == ["Assembly hall"]
    assert sorted(b["title"] for b in calendar(world.officer).data["bookings"]) == ["Assembly hall"]


def test_the_calendar_can_be_narrowed_to_a_campus(world):
    courtyard = Resource.objects.create(
        name="Courtyard", resource_type=Resource.TYPE_VENUE, department=world.facilities,
        campus=world.buwaate, total_quantity=1, is_bookable=True,
    )
    book(world.head, world.hall, at(0), at(2))
    book(world.head, courtyard, at(0), at(2))

    data = calendar(world.head, campus=world.buwaate.pk).data

    assert [v["name"] for v in data["venues"]] == ["Courtyard"]
    assert [b["resource"] for b in data["bookings"]] == ["Courtyard"]


def test_the_calendar_says_which_venues_are_booked_right_now_and_when_today(world):
    now = timezone.now()
    ResourceAllocation.objects.create(
        resource=world.hall, quantity=1, title="Right now", starts_at=now - timedelta(minutes=10),
        ends_at=now + timedelta(minutes=50), reserved_by=world.officer,
    )
    quiet = Resource.objects.create(
        name="Quiet room", resource_type=Resource.TYPE_VENUE, department=world.facilities,
        campus=world.kibuli, total_quantity=1, is_bookable=True,
    )

    venues = {v["name"]: v for v in calendar(world.officer, now - timedelta(days=1), now + timedelta(days=1)).data["venues"]}

    assert venues["Assembly hall"]["booked_now"] is True
    assert [b["title"] for b in venues["Assembly hall"]["today"]] == ["Right now"]
    assert venues["Quiet room"]["booked_now"] is False and venues["Quiet room"]["today"] == []
    assert quiet.pk == venues["Quiet room"]["id"]


def test_recent_bookings_are_the_latest_five_made(world):
    for number in range(7):
        book(world.officer, world.hall, at(number * 4), at(number * 4 + 1), title=f"Booking {number}")

    recent = calendar(world.officer).data["recent"]

    assert [b["title"] for b in recent] == [f"Booking {n}" for n in (6, 5, 4, 3, 2)]


def test_the_calendar_needs_a_sensible_range(world):
    client = client_for(world.officer)
    url = reverse("booking-calendar")

    assert client.get(url).status_code == 400
    assert client.get(url, {"from": "yesterday", "to": iso(at(1))}).status_code == 400
    assert client.get(url, {"from": iso(at(5)), "to": iso(at(1))}).status_code == 400
    assert client.get(url, {"from": iso(at(0)), "to": iso(at(24 * 90))}).status_code == 400
    assert client.get(url, {"from": iso(at(0)), "to": iso(at(5)), "campus": "kibuli"}).status_code == 400


def test_the_calendar_tells_the_page_what_the_viewer_may_do(world):
    assert calendar(world.officer).data["scope"] == {"role": "Campus Action Officer", "can_book": True, "can_override": False}
    assert calendar(world.head).data["scope"]["can_override"] is True


# ------------------------------------------------------------ scheduling rules


def rules(user):
    return client_for(user).get(reverse("scheduling-rules"))


def change(user, department, before, after):
    return client_for(user).patch(
        reverse("scheduling-rule", args=[department.pk]),
        {"buffer_before_minutes": before, "buffer_after_minutes": after},
        format="json",
    )


def test_the_rules_start_at_the_default_and_say_so(world):
    rows = rules(world.head).data["results"]

    assert len(rows) == 1
    assert rows[0] == {
        "department_id": world.facilities.pk,
        "department": "Facilities Management",
        "buffer_before_minutes": 30,
        "buffer_after_minutes": 30,
        "is_default": True,
        "can_edit": True,
    }
    assert rules(world.officer).data["results"][0]["can_edit"] is False
    assert {r["department"] for r in rules(world.admin).data["results"]} == {"Facilities Management", "ICT"}


def test_a_head_changes_their_own_departments_setup_time(world):
    response = change(world.head, world.facilities, 10, 20)

    assert response.status_code == 200, response.data
    assert (response.data["buffer_before_minutes"], response.data["buffer_after_minutes"]) == (10, 20)
    assert response.data["is_default"] is False
    assert effective_buffers(world.hall) == (10, 20)


def test_an_administrator_changes_any_department(world):
    assert change(world.admin, world.ict, 5, 5).status_code == 200


def test_a_head_cannot_change_another_department_and_others_cannot_change_any(world):
    assert change(world.head, world.ict, 5, 5).status_code == 403
    assert change(world.supervisor, world.facilities, 5, 5).status_code == 403
    assert change(world.officer, world.facilities, 5, 5).status_code == 403
    assert not SchedulingRule.objects.exists()


@pytest.mark.parametrize("before, after", [(-1, 0), (0, 241), (0, "x")])
def test_a_setup_time_must_be_between_none_and_four_hours(world, before, after):
    assert change(world.head, world.facilities, before, after).status_code == 400


def test_a_venue_s_own_setup_time_is_changed_on_the_resource_by_a_head_only(world):
    url = reverse("resource-detail", args=[world.hall.pk])

    ok = client_for(world.head).patch(
        url, {"buffer_before_minutes": 0, "buffer_after_minutes": 60}, format="json"
    )
    denied = client_for(world.supervisor).patch(url, {"buffer_before_minutes": 5}, format="json")

    assert ok.status_code == 200, ok.data
    assert (ok.data["effective_buffer_before"], ok.data["effective_buffer_after"]) == (0, 60)
    assert denied.status_code == 403
    cleared = client_for(world.head).patch(url, {"buffer_before_minutes": None}, format="json")
    assert cleared.data["buffer_before_minutes"] is None
    assert cleared.data["effective_buffer_before"] == 30


# --------------------------------------------------------- venue requests


def venue_request(
    world, venue="Hall for an event", start=None, end=None, title="Hall for the parents", venue_key="venue_wanted"
):
    return ServiceRequest.objects.create(
        ticket_type="SERVICE", status="OPEN", ticketNumber=f"REQ-VENUE-{ServiceRequest.objects.count() + 1}",
        requester=world.requester, department=world.facilities, campus=world.kibuli, category="Facilities",
        title=title, description="x", reportedBy="requester", assigned_to=world.officer,
        accepted_at=timezone.now(),
        service_details={
            venue_key: venue,
            # The request form stores the local time, as the people filling it in see it.
            "start": timezone.localtime(start or at(0)).strftime("%Y-%m-%dT%H:%M"),
            "end": timezone.localtime(end or at(2)).strftime("%Y-%m-%dT%H:%M"),
        },
    )


def lifecycle(user, ticket, action, **body):
    return client_for(user).post(
        reverse("ticket-lifecycle", args=[ticket.ticketNumber]), {"action": action, **body}, format="json"
    )


def test_a_venue_request_has_a_window_from_its_start_and_end(world):
    ticket = venue_request(world)

    start, end = requested_window(ticket)

    assert has_window(ticket)
    assert timezone.localtime(start).strftime("%H:%M") == timezone.localtime(at(0)).strftime("%H:%M")
    assert end > start


def test_a_venue_named_loosely_is_still_suggested(world):
    assert suggest_resource(venue_request(world), [world.hall]) == world.hall
    assert suggest_resource(venue_request(world, venue="The swimming pool", title="Pool"), [world.hall]) is None


def test_a_computer_lab_request_names_its_lab_in_which_lab(world):
    """The catalogue's "Book a computer lab" asks "Which lab", not "Venue"."""
    lab = Resource.objects.create(
        name="Computer Lab 1", resource_type=Resource.TYPE_VENUE, department=world.facilities,
        campus=world.kibuli, total_quantity=1, is_bookable=True,
    )
    ticket = venue_request(world, venue="Computer lab 1", title="Lab for a class", venue_key="which_lab")

    options = client_for(world.officer).get(reverse("ticket-resource-options", args=[ticket.ticketNumber])).data
    response = lifecycle(world.officer, ticket, "approve", resource=lab.pk)

    assert suggest_resource(ticket, [lab]) == lab
    assert options["needs_resource"] is True and options["booking"] is True
    assert options["suggested_id"] == lab.pk
    assert response.status_code == 200, response.data
    assert [(b["resource"], b["ticket_number"]) for b in calendar(world.officer).data["bookings"]] == [
        ("Computer Lab 1", ticket.ticketNumber)
    ]


def test_approving_a_venue_request_books_the_venue_on_the_calendar(world):
    ticket = venue_request(world)

    options = client_for(world.officer).get(reverse("ticket-resource-options", args=[ticket.ticketNumber])).data
    response = lifecycle(world.officer, ticket, "approve", resource=world.hall.pk)

    assert options["needs_resource"] is True and options["booking"] is True
    assert options["suggested_id"] == world.hall.pk
    assert options["resources"][0]["is_bookable"] is True and options["resources"][0]["free"] == 1
    assert response.status_code == 200, response.data
    booked = calendar(world.officer).data["bookings"]
    assert [(b["source"], b["ticket_number"], b["title"]) for b in booked] == [
        ("request", ticket.ticketNumber, "Hall for the parents")
    ]
    assert (booked[0]["buffer_before_minutes"], booked[0]["buffer_after_minutes"]) == (30, 30)


def test_a_clash_with_a_calendar_booking_blocks_the_approval_and_names_it(world):
    book(world.officer, world.hall, at(0), at(2), title="Staff briefing")
    ticket = venue_request(world, start=at(1), end=at(3))

    response = lifecycle(world.officer, ticket, "approve", resource=world.hall.pk)

    assert response.status_code == 409
    assert response.data["detail"] == "Assembly hall is already booked at those times."
    assert [c["title"] for c in response.data["capacity"]["clashes"]] == ["Staff briefing"]
    options = client_for(world.officer).get(reverse("ticket-resource-options", args=[ticket.ticketNumber])).data
    assert options["resources"][0]["free"] == 0
    assert [c["title"] for c in options["resources"][0]["clashes"]] == ["Staff briefing"]


def test_a_head_can_approve_a_venue_request_over_a_clash(world):
    book(world.officer, world.hall, at(0), at(2))
    ticket = venue_request(world, start=at(1), end=at(3))

    response = lifecycle(world.head, ticket, "approve", resource=world.hall.pk, override_reason="The head asked.")

    assert response.status_code == 200, response.data
    assert response.data["allocation"]["over_capacity"] is True


def test_a_request_with_a_start_and_end_but_no_matching_venue_approves_as_before(world):
    ticket = venue_request(world, venue="The swimming pool", title="Pool party")

    response = lifecycle(world.officer, ticket, "approve")

    assert response.status_code == 200
    assert not ResourceAllocation.objects.exists()


def test_declining_a_venue_request_frees_the_time(world):
    ticket = venue_request(world)
    lifecycle(world.officer, ticket, "approve", resource=world.hall.pk)
    assert book(world.other_officer, world.hall, at(0), at(2)).status_code == 409

    lifecycle(world.officer, ticket, "decline", reason="The hall is being painted.")

    assert book(world.other_officer, world.hall, at(0), at(2)).status_code == 201


# ------------------------------------------------------------ bus requests


def bus_request(world, bus="Mini bus", start=None, end=None):
    """The school bus booking form: Which bus, Departure and Return."""
    return ServiceRequest.objects.create(
        ticket_type="SERVICE", status="OPEN", ticketNumber=f"REQ-BUS-{ServiceRequest.objects.count() + 1}",
        requester=world.requester, department=world.facilities, campus=world.kibuli, category="Transport",
        title="School bus booking for field trip or sport fixture", description="x", reportedBy="requester",
        assigned_to=world.officer, accepted_at=timezone.now(),
        service_details={
            "which_bus": bus,
            "destination": "Jinja",
            "departure": timezone.localtime(start or at(0)).strftime("%Y-%m-%dT%H:%M"),
            "return": timezone.localtime(end or at(8)).strftime("%Y-%m-%dT%H:%M"),
            "number_of_passengers": 30,
        },
    )


@pytest.fixture
def buses(world):
    return {
        name: Resource.objects.create(
            name=name, resource_type=Resource.TYPE_VEHICLE, department=world.facilities,
            campus=world.kibuli, total_quantity=1, is_bookable=True,
        )
        for name in ("Large bus", "Mini bus", "Coaster")
    }


def test_a_bus_request_has_a_window_from_its_departure_and_return(world):
    ticket = bus_request(world)

    start, end = requested_window(ticket)

    assert has_window(ticket)
    assert end > start


def test_a_bus_request_suggests_the_bus_it_names(world, buses):
    assert suggest_resource(bus_request(world, bus="Coaster"), list(buses.values())) == buses["Coaster"]
    assert suggest_resource(bus_request(world, bus="Large bus"), list(buses.values())) == buses["Large bus"]


def test_approving_a_bus_request_books_the_bus_and_a_second_one_at_that_time_is_refused(world, buses):
    first, second = bus_request(world), bus_request(world, start=at(2), end=at(6))

    options = client_for(world.officer).get(reverse("ticket-resource-options", args=[first.ticketNumber])).data
    approved = lifecycle(world.officer, first, "approve", resource=buses["Mini bus"].pk)
    refused = lifecycle(world.officer, second, "approve", resource=buses["Mini bus"].pk)
    other = lifecycle(world.officer, bus_request(world, start=at(2), end=at(6)), "approve", resource=buses["Coaster"].pk)

    assert options["needs_resource"] is True and options["booking"] is True
    assert options["suggested_id"] == buses["Mini bus"].pk
    assert approved.status_code == 200, approved.data
    assert refused.status_code in (400, 409), refused.data
    assert other.status_code == 200, other.data
    assert sorted(b["resource"] for b in calendar(world.officer).data["bookings"]) == ["Coaster", "Mini bus"]


def test_the_allocation_says_whether_it_is_a_booked_room(world):
    ticket = venue_request(world, start=at(1), end=at(3))

    response = lifecycle(world.officer, ticket, "approve", resource=world.hall.pk)

    assert response.status_code == 200, response.data
    assert response.data["allocation"]["bookable"] is True
