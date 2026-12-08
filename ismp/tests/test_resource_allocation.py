"""Reserving, issuing and taking back units of a resource for a service request."""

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
    ResourceAdjustment,
    ResourceAllocation,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.resource_allocation import (
    free_units,
    held_now,
    is_borrowed,
    peak_holds,
    requested_quantity,
    requested_window,
    suggest_resource,
)

pytestmark = pytest.mark.django_db

User = get_user_model()
FUTURE = timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(days=5)


def stamp(moment):
    """A date and time the way the request form stores one."""
    return timezone.localtime(moment).strftime("%Y-%m-%dT%H:%M")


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
    requester = make_user("requester", "Staff")
    projectors = Resource.objects.create(
        name="Projectors",
        resource_type=Resource.TYPE_AV,
        department=facilities,
        campus=kibuli,
        total_quantity=14,
    )
    return type(
        "World",
        (),
        {
            "facilities": facilities,
            "ict": ict,
            "kibuli": kibuli,
            "buwaate": buwaate,
            "requester": requester,
            "projectors": projectors,
            "officer": make_user("officer", "Campus Action Officer", kibuli, facilities),
            "supervisor": make_user("super", "Department Supervisor", kibuli, facilities),
            "head": make_user("head", "Department Head", None, facilities),
            "admin": make_user("admin", "Administrator"),
        },
    )


_numbers = iter(range(1, 10_000))


def make_request(world, quantity=2, start=None, end=None, title="Projector for the hall", **extra):
    start = start or FUTURE
    end = end or FUTURE + timedelta(hours=8)
    details = {"quantity": quantity, "needed_from": stamp(start), "return_by": stamp(end), "item": "Projector"}
    details.update(extra.pop("service_details", {}))
    fields = {
        "ticket_type": "SERVICE",
        "status": "OPEN",
        "ticketNumber": f"REQ-ALLOC-{next(_numbers):04d}",
        "requester": world.requester,
        "department": world.facilities,
        "campus": world.kibuli,
        "category": "Facilities Management",
        "title": title,
        "description": "Needed.",
        "reportedBy": "requester",
        "assigned_to": world.officer,
        "accepted_at": timezone.now(),
        "service_details": details,
    }
    fields.update(extra)
    return ServiceRequest.objects.create(**fields)


def act(user, ticket, action, **body):
    return client_for(user).post(
        reverse("ticket-lifecycle", args=[ticket.ticketNumber]),
        {"action": action, **body},
        format="json",
    )


def approve(world, ticket, user=None, **body):
    body.setdefault("resource", world.projectors.pk)
    return act(user or world.officer, ticket, "approve", **body)


# ----------------------------------------------------- reading the request


def test_a_request_with_a_return_time_is_borrowed(world):
    assert is_borrowed(make_request(world))
    assert not is_borrowed(make_request(world, service_details={"return_by": ""}))


def test_the_quantity_and_the_window_come_from_the_answers(world):
    ticket = make_request(world, quantity=3)

    start, end = requested_window(ticket)

    assert requested_quantity(ticket) == 3
    assert start == FUTURE and end == FUTURE + timedelta(hours=8)


@pytest.mark.parametrize("value", [None, "", "many", 0, -2])
def test_a_quantity_that_is_not_a_positive_number_is_none(world, value):
    assert requested_quantity(make_request(world, quantity=value)) is None


@pytest.mark.parametrize(
    "item, title, expected",
    [
        ("Projector", "x", "Projectors"),
        ("Chairs", "x", "Classroom chairs"),
        ("PA system", "x", "PA systems"),
        ("", "Projector for the hall", "Projectors"),
        ("Tents", "A tent for sports day", None),
        ("", "Something else entirely", None),
    ],
)
def test_a_request_is_matched_to_the_stock_it_probably_means(world, item, title, expected):
    stock = [
        world.projectors,
        Resource.objects.create(
            name="Classroom chairs", resource_type=Resource.TYPE_FURNITURE,
            department=world.facilities, campus=world.kibuli, total_quantity=50,
        ),
        Resource.objects.create(
            name="PA systems", resource_type=Resource.TYPE_AV,
            department=world.facilities, campus=world.kibuli, total_quantity=5,
        ),
    ]
    ticket = make_request(world, title=title, service_details={"item": item})

    match = suggest_resource(ticket, stock)

    assert (match.name if match else None) == expected


# ------------------------------------------------------------- reserving


def test_approving_reserves_the_units_for_the_dates_asked_for(world):
    ticket = make_request(world, quantity=3)

    response = approve(world, ticket)

    assert response.status_code == 200, response.data
    allocation = ResourceAllocation.objects.get(service_request=ticket)
    assert (allocation.quantity, allocation.status) == (3, ResourceAllocation.STATUS_RESERVED)
    assert allocation.starts_at == FUTURE and allocation.ends_at == FUTURE + timedelta(hours=8)
    assert allocation.resource == world.projectors
    assert response.data["allocation"]["quantity"] == 3
    assert response.data["allocation"]["code"] == world.projectors.code
    entry = TicketAuditEntry.objects.get(
        service_request=ticket, action=TicketAuditEntry.ACTION_REQUEST_APPROVED
    )
    assert "Reserved 3 x Projectors" in entry.reason


def test_the_officer_can_reserve_fewer_than_were_asked_for(world):
    ticket = make_request(world, quantity=3)

    approve(world, ticket, quantity=2)

    assert ResourceAllocation.objects.get(service_request=ticket).quantity == 2


def test_a_borrowed_request_must_say_where_it_comes_from_when_there_is_stock(world):
    ticket = make_request(world)

    response = act(world.officer, ticket, "approve")

    assert response.status_code == 400
    assert "resource" in response.data
    ticket.refresh_from_db()
    assert ticket.approved_at is None


def test_it_can_be_approved_as_not_tracked_in_the_register(world):
    ticket = make_request(world)

    response = act(world.officer, ticket, "approve", untracked=True)

    assert response.status_code == 200
    assert not ResourceAllocation.objects.filter(service_request=ticket).exists()
    entry = TicketAuditEntry.objects.get(
        service_request=ticket, action=TicketAuditEntry.ACTION_REQUEST_APPROVED
    )
    assert "Not tracked" in entry.reason


def test_a_department_with_no_stock_registered_can_approve_freely(world):
    world.projectors.delete()
    ticket = make_request(world)

    assert act(world.officer, ticket, "approve").status_code == 200


def test_a_request_with_nothing_to_return_needs_no_resource(world):
    ticket = make_request(world, service_details={"return_by": ""})

    assert act(world.officer, ticket, "approve").status_code == 200
    assert not ResourceAllocation.objects.filter(service_request=ticket).exists()


def test_the_resource_must_be_on_the_requests_own_campus_and_department(world):
    elsewhere = Resource.objects.create(
        name="Projectors", resource_type=Resource.TYPE_AV,
        department=world.facilities, campus=world.buwaate, total_quantity=9,
    )
    other_department = Resource.objects.create(
        name="Projectors", resource_type=Resource.TYPE_AV,
        department=world.ict, campus=world.kibuli, total_quantity=9,
    )
    ticket = make_request(world)

    for resource in (elsewhere, other_department):
        response = approve(world, ticket, resource=resource.pk)
        assert response.status_code == 400
        assert "resource" in response.data


def test_a_request_without_a_quantity_needs_one_to_reserve(world):
    ticket = make_request(world, quantity="")

    response = approve(world, ticket)

    assert response.status_code == 400
    assert "quantity" in response.data


# -------------------------------------------------------------- capacity


def test_it_is_blocked_when_not_enough_is_free(world):
    approve(world, make_request(world, quantity=12))
    ticket = make_request(world, quantity=5)

    response = approve(world, ticket)

    assert response.status_code == 409
    assert response.data["capacity"]["free"] == 2
    assert response.data["capacity"]["asked"] == 5
    assert response.data["capacity"]["usable"] == 14
    assert "Only 2 of 14 Projectors are free" in response.data["detail"]
    ticket.refresh_from_db()
    assert ticket.approved_at is None
    assert not ResourceAllocation.objects.filter(service_request=ticket).exists()


def test_the_last_free_unit_can_be_taken(world):
    approve(world, make_request(world, quantity=12))

    assert approve(world, make_request(world, quantity=2)).status_code == 200
    assert free_units(world.projectors, FUTURE, FUTURE + timedelta(hours=8)) == 0


def test_units_in_repair_are_not_free(world):
    world.projectors.under_repair_quantity = 4
    world.projectors.save()

    response = approve(world, make_request(world, quantity=11))

    assert response.status_code == 409
    assert response.data["capacity"]["usable"] == 10


def test_loans_at_different_times_do_not_add_up(world):
    approve(world, make_request(world, quantity=14, start=FUTURE, end=FUTURE + timedelta(hours=4)))

    later = make_request(
        world, quantity=14, start=FUTURE + timedelta(days=1), end=FUTURE + timedelta(days=1, hours=4)
    )

    assert approve(world, later).status_code == 200


def test_back_to_back_loans_do_not_clash(world):
    first_end = FUTURE + timedelta(hours=4)
    approve(world, make_request(world, quantity=14, start=FUTURE, end=first_end))

    next_one = make_request(world, quantity=14, start=first_end, end=first_end + timedelta(hours=4))

    assert approve(world, next_one).status_code == 200


def test_overlapping_loans_add_up(world):
    approve(world, make_request(world, quantity=8, start=FUTURE, end=FUTURE + timedelta(hours=4)))
    overlapping = make_request(
        world, quantity=8, start=FUTURE + timedelta(hours=2), end=FUTURE + timedelta(hours=6)
    )

    assert approve(world, overlapping).status_code == 409


def test_a_request_with_no_return_time_holds_the_units_for_good(world):
    approve(world, make_request(world, quantity=14, service_details={"return_by": ""}), untracked=False)
    later = make_request(
        world, quantity=1, start=FUTURE + timedelta(days=30), end=FUTURE + timedelta(days=31)
    )

    # The first one had no return time, so it has no end and still holds all 14.
    assert approve(world, later).status_code == 409


def test_an_issued_loan_holds_its_units_until_they_are_back_even_past_the_due_time(world):
    past = timezone.now() - timedelta(days=3)
    out = make_request(world, quantity=10, start=past, end=past + timedelta(hours=4))
    approve(world, out)
    act(world.officer, out, "provide")
    nobody_has_returned_them = make_request(
        world, quantity=10, start=FUTURE, end=FUTURE + timedelta(hours=2)
    )

    response = approve(world, nobody_has_returned_them)

    assert response.status_code == 409
    assert response.data["capacity"]["free"] == 4


def test_a_reservation_that_is_over_no_longer_holds_anything(world):
    past = timezone.now() - timedelta(days=3)
    ResourceAllocation.objects.create(
        resource=world.projectors, quantity=14, starts_at=past, ends_at=past + timedelta(hours=2),
        status=ResourceAllocation.STATUS_RESERVED, ticket_number="OLD",
    )

    assert free_units(world.projectors, FUTURE, FUTURE + timedelta(hours=1)) == 14


def test_the_peak_is_what_counts_not_the_sum(world):
    for hours in (0, 5):
        ResourceAllocation.objects.create(
            resource=world.projectors, quantity=9,
            starts_at=FUTURE + timedelta(hours=hours), ends_at=FUTURE + timedelta(hours=hours + 2),
            status=ResourceAllocation.STATUS_RESERVED, ticket_number="X",
        )

    assert peak_holds(world.projectors) == 9


# -------------------------------------------------------------- override


SHORT_BY = dict(quantity=5)


def over_capacity(world):
    approve(world, make_request(world, quantity=12))
    return make_request(world, **SHORT_BY)


def test_an_officer_cannot_override_the_check(world):
    ticket = over_capacity(world)

    response = approve(world, ticket, override_reason="The head asked for it.")

    assert response.status_code == 403
    assert response.data["capacity"]["can_override"] is False
    assert not ResourceAllocation.objects.filter(service_request=ticket).exists()


def test_a_supervisor_cannot_override_the_check(world):
    ticket = over_capacity(world)

    assert approve(world, ticket, user=world.supervisor, override_reason="x").status_code == 403


@pytest.mark.parametrize("who", ["head", "admin"])
def test_a_head_or_an_administrator_can_approve_over_capacity_with_a_reason(world, who):
    ticket = over_capacity(world)
    assert approve(world, ticket, user=getattr(world, who)).status_code == 409

    response = approve(
        world, ticket, user=getattr(world, who), override_reason="Prize-giving needs them all"
    )

    assert response.status_code == 200, response.data
    allocation = ResourceAllocation.objects.get(service_request=ticket)
    assert allocation.over_capacity is True
    assert allocation.override_reason == "Prize-giving needs them all"
    assert allocation.override_by == getattr(world, who)
    entry = TicketAuditEntry.objects.get(
        service_request=ticket, action=TicketAuditEntry.ACTION_REQUEST_APPROVED
    )
    assert "over capacity" in entry.reason and "Prize-giving needs them all" in entry.reason
    assert response.data["allocation"]["over_capacity"] is True


def test_the_override_is_not_needed_when_there_is_room(world):
    response = approve(world, make_request(world, quantity=2), user=world.head, override_reason="Not needed")

    assert response.status_code == 200
    assert ResourceAllocation.objects.get().over_capacity is False


# ---------------------------------------------------- issue, return, release


def test_providing_issues_the_reserved_units(world):
    ticket = make_request(world, quantity=3)
    approve(world, ticket)

    response = act(world.officer, ticket, "provide")

    assert response.status_code == 200
    allocation = ResourceAllocation.objects.get(service_request=ticket)
    assert allocation.status == ResourceAllocation.STATUS_ISSUED
    assert allocation.issued_by == world.officer and allocation.issued_at is not None
    assert response.data["allocation"]["status"] == "ISSUED"


def test_completing_a_loan_needs_the_condition_it_came_back_in(world):
    ticket = make_request(world, quantity=3)
    approve(world, ticket)
    act(world.officer, ticket, "provide")

    response = act(world.officer, ticket, "complete", summary="All back on the shelf.")

    assert response.status_code == 400
    assert "condition" in response.data
    ticket.refresh_from_db()
    assert ticket.status == "IN_PROGRESS"


def test_units_that_come_back_good_are_free_again(world):
    ticket = make_request(world, quantity=3)
    approve(world, ticket)
    act(world.officer, ticket, "provide")

    response = act(
        world.officer, ticket, "complete", summary="All three back and working.", condition="good"
    )

    assert response.status_code == 200, response.data
    allocation = ResourceAllocation.objects.get(service_request=ticket)
    assert allocation.status == ResourceAllocation.STATUS_RETURNED
    assert allocation.condition == ResourceAllocation.CONDITION_GOOD
    assert allocation.returned_by == world.officer
    assert allocation.return_note == "All three back and working."
    world.projectors.refresh_from_db()
    assert (world.projectors.total_quantity, world.projectors.under_repair_quantity) == (14, 0)
    assert free_units(world.projectors, FUTURE, FUTURE + timedelta(hours=8)) == 14


def test_a_damaged_unit_goes_for_repair_and_is_recorded(world):
    ticket = make_request(world, quantity=3)
    approve(world, ticket)
    act(world.officer, ticket, "provide")

    act(world.officer, ticket, "complete", summary="One has a cracked lens.", condition="damaged")

    world.projectors.refresh_from_db()
    assert world.projectors.under_repair_quantity == 3
    entry = world.projectors.adjustments.get(kind=ResourceAdjustment.KIND_REPAIR_STARTED)
    assert entry.quantity == 3 and ticket.ticketNumber in entry.reason
    assert free_units(world.projectors, FUTURE, FUTURE + timedelta(hours=8)) == 11


def test_a_lost_unit_leaves_the_stock(world):
    ticket = make_request(world, quantity=3)
    approve(world, ticket)
    act(world.officer, ticket, "provide")

    act(world.officer, ticket, "complete", summary="Not returned by the borrower.", condition="lost")

    world.projectors.refresh_from_db()
    assert world.projectors.total_quantity == 11
    entry = world.projectors.adjustments.get(kind=ResourceAdjustment.KIND_LOST)
    assert entry.quantity == 3 and entry.total_after == 11


def test_an_unknown_condition_is_refused(world):
    ticket = make_request(world, quantity=3)
    approve(world, ticket)

    assert act(world.officer, ticket, "complete", summary="Done done.", condition="shiny").status_code == 400


def test_a_loan_can_be_completed_straight_from_approved_too(world):
    ticket = make_request(world, quantity=3)
    approve(world, ticket)

    response = act(world.officer, ticket, "complete", summary="Never needed it.", condition="good")

    assert response.status_code == 200
    assert ResourceAllocation.objects.get().status == ResourceAllocation.STATUS_RETURNED


def test_declining_frees_the_reserved_units(world):
    ticket = make_request(world, quantity=14)
    approve(world, ticket)
    assert approve(world, make_request(world, quantity=1)).status_code == 409

    act(world.officer, ticket, "decline", reason="The hall is closed that day.")

    assert ResourceAllocation.objects.get(service_request=ticket).status == ResourceAllocation.STATUS_RELEASED
    assert approve(world, make_request(world, quantity=14)).status_code == 200


def test_resolving_with_the_old_status_control_frees_the_units_too(world):
    ticket = make_request(world, quantity=3)
    approve(world, ticket)

    response = client_for(world.officer).patch(
        reverse("ticket-status-update", args=[ticket.ticketNumber]),
        {"status": "RESOLVED", "resolution_summary": "Done without the return step."},
        format="json",
    )

    assert response.status_code == 200, response.data
    allocation = ResourceAllocation.objects.get(service_request=ticket)
    assert allocation.status == ResourceAllocation.STATUS_RETURNED
    assert allocation.condition == ""


# -------------------------------------------------------- the register


def test_allocated_counts_units_held_now_and_ignores_future_reservations(world):
    now = timezone.now()
    out = make_request(world, quantity=4, start=now - timedelta(hours=1), end=now + timedelta(hours=3))
    approve(world, out)
    act(world.officer, out, "provide")
    approve(world, make_request(world, quantity=5, start=FUTURE, end=FUTURE + timedelta(hours=2)))

    assert held_now([world.projectors.pk])[world.projectors.pk] == 4
    row = client_for(world.head).get(reverse("resource-list")).data["results"][0]
    assert row["allocated"] == 4
    assert row["available"] == 10


def test_a_waiting_request_counts_as_pending(world):
    make_request(world, quantity=2)
    make_request(world, quantity=3)
    make_request(world, quantity=9, title="A tent for sports day", service_details={"item": "Tents"})

    row = client_for(world.head).get(reverse("resource-list")).data["results"][0]

    assert row["pending"] == 5
    assert row["net_available"] == row["available"] - 5


def test_an_approved_request_is_no_longer_pending(world):
    ticket = make_request(world, quantity=2)
    approve(world, ticket)

    row = client_for(world.head).get(reverse("resource-list")).data["results"][0]

    assert row["pending"] == 0


def test_the_detail_lists_the_loans(world):
    ticket = make_request(world, quantity=3, title="Projector for the hall")
    approve(world, ticket)

    data = client_for(world.head).get(reverse("resource-detail", args=[world.projectors.pk])).data

    assert len(data["allocations"]) == 1
    loan = data["allocations"][0]
    assert loan["ticket_number"] == ticket.ticketNumber
    assert loan["title"] == "Projector for the hall"
    assert loan["quantity"] == 3 and loan["status"] == "RESERVED"


def test_units_promised_to_requests_cannot_be_taken_away(world):
    approve(world, make_request(world, quantity=10))

    over = client_for(world.head).post(
        reverse("resource-adjust", args=[world.projectors.pk]),
        {"kind": "remove", "quantity": 5, "reason": "Moved"},
        format="json",
    )
    ok = client_for(world.head).post(
        reverse("resource-adjust", args=[world.projectors.pk]),
        {"kind": "remove", "quantity": 4, "reason": "Moved"},
        format="json",
    )
    below = client_for(world.head).post(
        reverse("resource-adjust", args=[world.projectors.pk]),
        {"kind": "correct", "quantity": 9, "reason": "Recount"},
        format="json",
    )

    assert over.status_code == 400
    assert ok.status_code == 200
    assert below.status_code == 400


def test_a_resource_with_units_out_cannot_be_retired(world):
    approve(world, make_request(world, quantity=3))

    response = client_for(world.head).post(
        reverse("resource-retire", args=[world.projectors.pk]),
        {"action": "retire", "reason": "Sold"},
        format="json",
    )

    assert response.status_code == 400
    assert "out or reserved" in response.data["action"][0]


# ---------------------------------------------------------- the dialog


def test_the_options_list_the_stock_with_how_many_are_free_for_those_dates(world):
    approve(world, make_request(world, quantity=12))
    ticket = make_request(world, quantity=5)

    response = client_for(world.officer).get(
        reverse("ticket-resource-options", args=[ticket.ticketNumber])
    )

    assert response.status_code == 200
    data = response.data
    assert data["borrowed"] is True and data["needs_resource"] is True
    assert data["quantity"] == 5
    assert data["suggested_id"] == world.projectors.pk
    assert data["can_override"] is False
    assert data["resources"] == [
        {
            "id": world.projectors.pk,
            "code": world.projectors.code,
            "name": "Projectors",
            "total": 14,
            "under_repair": 0,
            "free": 2,
            "is_bookable": False,
            "clashes": [],
        }
    ]


def test_the_options_tell_a_head_they_may_override(world):
    ticket = make_request(world)

    response = client_for(world.head).get(
        reverse("ticket-resource-options", args=[ticket.ticketNumber])
    )

    assert response.data["can_override"] is True


def test_nothing_is_needed_for_a_request_with_no_stock(world):
    world.projectors.delete()
    ticket = make_request(world)

    data = client_for(world.officer).get(
        reverse("ticket-resource-options", args=[ticket.ticketNumber])
    ).data

    assert data["needs_resource"] is False and data["resources"] == []


def test_the_options_are_only_for_requests_in_the_queue(world):
    ticket = make_request(world)
    outsider = make_user("outsider", "Campus Action Officer", world.kibuli, world.ict)

    response = client_for(outsider).get(
        reverse("ticket-resource-options", args=[ticket.ticketNumber])
    )

    assert response.status_code == 404


def test_the_queue_shows_what_a_request_has_set_aside(world):
    ticket = make_request(world, quantity=3)
    approve(world, ticket)

    rows = client_for(world.officer).get(reverse("campus-queue"), {"kind": "service"}).data["results"]
    row = next(item for item in rows if item["ticket_number"] == ticket.ticketNumber)

    assert row["allocation"]["quantity"] == 3
    assert row["allocation"]["resource"] == "Projectors"
    assert row["allocation"]["status"] == "RESERVED"
    assert all(item["allocation"] is None for item in rows if item is not row)


def test_a_booked_room_counts_as_allocated_only_inside_its_window(world):
    from ismp.models import ResourceAllocation

    now = timezone.now()
    world.projectors.is_bookable = True
    world.projectors.save()
    for start, end in ((now + timedelta(days=2), now + timedelta(days=2, hours=2)),):
        ResourceAllocation.objects.create(
            resource=world.projectors, quantity=1, starts_at=start, ends_at=end,
            status=ResourceAllocation.STATUS_ISSUED,
        )
    assert held_now([world.projectors.pk]).get(world.projectors.pk, 0) == 0

    ResourceAllocation.objects.create(
        resource=world.projectors, quantity=1, starts_at=now - timedelta(hours=1),
        ends_at=now + timedelta(hours=1), status=ResourceAllocation.STATUS_ISSUED,
    )
    assert held_now([world.projectors.pk])[world.projectors.pk] == 1
