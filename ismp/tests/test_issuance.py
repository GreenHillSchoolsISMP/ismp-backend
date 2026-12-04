"""Issuance and returns: the register of what is out, and recording issues and returns."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.issuance import issue_status
from ismp.models import (
    Campus,
    Department,
    Resource,
    ResourceAdjustment,
    ResourceAllocation,
    ServiceRequest,
    UserProfile,
)

pytestmark = pytest.mark.django_db

User = get_user_model()
NOW = timezone.now()


def make_user(username, role, campus=None, department=None, full_name=""):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department, full_name=full_name or username.title()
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
    admin_dept = Department.objects.create(name="Administration")
    kibuli = Campus.objects.create(name="Kibuli")
    buwaate = Campus.objects.create(name="Buwaate")
    projectors = Resource.objects.create(
        name="Projectors", resource_type=Resource.TYPE_AV, department=facilities, campus=kibuli, total_quantity=14,
    )
    hall = Resource.objects.create(
        name="Assembly hall", resource_type=Resource.TYPE_VENUE, department=facilities, campus=kibuli,
        total_quantity=1, is_bookable=True,
    )
    requester = make_user("mary", "Staff", department=admin_dept, full_name="Mary Akello")
    return type(
        "World",
        (),
        {
            "facilities": facilities, "ict": ict, "kibuli": kibuli, "buwaate": buwaate,
            "projectors": projectors, "hall": hall, "requester": requester,
            "officer": make_user("officer", "Campus Action Officer", kibuli, facilities),
            "supervisor": make_user("super", "Department Supervisor", kibuli, facilities),
            "head": make_user("head", "Department Head", None, facilities),
            "admin": make_user("admin", "Administrator"),
            "ict_officer": make_user("ictoff", "Campus Action Officer", kibuli, ict),
            "staff": make_user("plain", "Staff"),
        },
    )


_n = iter(range(1, 9999))


def request_ticket(world, **extra):
    fields = dict(
        ticket_type="SERVICE", status="IN_PROGRESS", ticketNumber=f"REQ-ISS-{next(_n):04d}",
        requester=world.requester, department=world.facilities, campus=world.kibuli,
        category="Facilities", title="Projector for the hall", description="x",
        reportedBy="Mary Akello", assigned_to=world.officer, accepted_at=NOW,
    )
    fields.update(extra)
    return ServiceRequest.objects.create(**fields)


def line(world, status=ResourceAllocation.STATUS_ISSUED, quantity=1, due=None, ticket=None, resource=None, **extra):
    fields = dict(
        resource=resource or world.projectors, quantity=quantity, status=status,
        starts_at=NOW - timedelta(days=2), ends_at=due,
        issued_at=NOW - timedelta(days=2) if status == ResourceAllocation.STATUS_ISSUED else None,
        service_request=ticket, ticket_number=ticket.ticketNumber if ticket else "",
    )
    fields.update(extra)
    return ResourceAllocation.objects.create(**fields)


def register(user, **params):
    return client_for(user).get(reverse("issuance"), params)


def issue(user, resource, **body):
    payload = {"resource": resource.pk, "quantity": 1, "holder_name": "Peter Ouma", **body}
    return client_for(user).post(reverse("issuance"), payload, format="json")


def give_back(user, allocation, **body):
    return client_for(user).post(reverse("issuance-return", args=[allocation.pk]), body, format="json")


def due_on(days):
    """A due time on a given day from today, at noon in the school's time zone."""
    day = timezone.localdate() + timedelta(days=days)
    return timezone.make_aware(timezone.datetime(day.year, day.month, day.day, 12, 0))


def stamp(moment):
    """A date and time the way the request form stores one."""
    return timezone.localtime(moment).strftime("%Y-%m-%dT%H:%M")


# ------------------------------------------------------------------ the state


@pytest.mark.parametrize(
    "status, days, expected",
    [
        (ResourceAllocation.STATUS_RESERVED, 3, "reserved"),
        (ResourceAllocation.STATUS_ISSUED, 5, "in_use"),
        (ResourceAllocation.STATUS_ISSUED, 0, "due_today"),
        (ResourceAllocation.STATUS_ISSUED, -1, "overdue"),
        (ResourceAllocation.STATUS_RETURNED, -9, "returned"),
    ],
)
def test_a_line_is_in_the_state_its_status_and_due_day_say(world, status, days, expected):
    allocation = line(world, status=status, due=due_on(days))

    assert issue_status(allocation, timezone.localdate()) == expected


def test_a_loan_with_no_due_time_is_in_use_and_never_overdue(world):
    assert issue_status(line(world, due=None), timezone.localdate()) == "in_use"


def test_due_today_is_decided_by_the_day_not_the_hour(world):
    early = line(world, due=due_on(0).replace(hour=0, minute=5))
    late = line(world, due=due_on(0).replace(hour=23, minute=55))
    today = timezone.localdate()

    assert issue_status(early, today) == issue_status(late, today) == "due_today"


# ----------------------------------------------------------------- register


def test_the_register_lists_each_loan_with_who_has_it(world):
    ticket = request_ticket(world)
    line(world, quantity=2, due=due_on(1), ticket=ticket)

    data = register(world.officer).data
    row = data["results"][0]

    assert row["issue_code"] == f"ISS-{ResourceAllocation.objects.get().pk:04d}"
    assert (row["resource"], row["quantity"], row["campus"]) == ("Projectors", 2, "Kibuli")
    assert (row["holder"], row["holder_department"]) == ("Mary Akello", "Administration")
    assert row["ticket_number"] == ticket.ticketNumber and row["source"] == "request"
    assert row["status"] == "in_use" and row["request_ready"] is True


def test_a_directly_issued_item_shows_the_name_it_was_given_to(world):
    line(world, holder_name="Sarah Namutebi", holder_department="Science Department", due=due_on(2))

    row = register(world.officer).data["results"][0]

    assert (row["holder"], row["holder_department"], row["source"]) == ("Sarah Namutebi", "Science Department", "direct")
    assert row["request_ready"] is False


def test_the_cards_count_what_is_out_due_today_overdue_and_reserved(world):
    line(world, quantity=1, due=due_on(3))
    line(world, quantity=2, due=due_on(0))
    line(world, quantity=1, due=due_on(-2))
    line(world, status=ResourceAllocation.STATUS_RESERVED, quantity=4, due=due_on(5))
    line(world, status=ResourceAllocation.STATUS_RETURNED, due=due_on(-8), returned_at=NOW)

    summary = register(world.officer).data["summary"]

    assert summary == {"out": 3, "units_out": 4, "due_today": 1, "overdue": 1, "reserved": 1}


def test_returned_items_are_hidden_until_asked_for_and_only_recent_ones_show(world):
    line(world, status=ResourceAllocation.STATUS_RETURNED, returned_at=NOW - timedelta(days=2))
    line(world, status=ResourceAllocation.STATUS_RETURNED, returned_at=NOW - timedelta(days=90))
    line(world, due=due_on(1))

    assert len(register(world.officer).data["results"]) == 1
    shown = register(world.officer, include_returned="true").data["results"]
    assert sorted(row["status"] for row in shown) == ["in_use", "returned"]


def test_a_venue_is_not_on_the_issue_register(world):
    ResourceAllocation.objects.create(
        resource=world.hall, quantity=1, starts_at=NOW, ends_at=NOW + timedelta(hours=2),
        status=ResourceAllocation.STATUS_RESERVED, title="Meeting",
    )

    assert register(world.officer).data["results"] == []


def test_each_role_sees_only_what_it_may(world):
    other_campus = Resource.objects.create(
        name="Projectors", resource_type=Resource.TYPE_AV, department=world.facilities,
        campus=world.buwaate, total_quantity=5,
    )
    ict_stock = Resource.objects.create(
        name="Laptops", resource_type=Resource.TYPE_IT, department=world.ict, campus=world.kibuli, total_quantity=5,
    )
    line(world, holder_name="Here")
    line(world, resource=other_campus, holder_name="There")
    line(world, resource=ict_stock, holder_name="ICT")

    def holders(user):
        return sorted(row["holder"] for row in register(user).data["results"])

    assert holders(world.admin) == ["Here", "ICT", "There"]
    assert holders(world.head) == ["Here", "There"]
    assert holders(world.supervisor) == ["Here"]
    assert holders(world.officer) == ["Here"]
    assert holders(world.ict_officer) == ["ICT"]


def test_a_signed_out_visitor_and_plain_staff_are_refused(world):
    assert APIClient().get(reverse("issuance")).status_code in (401, 403)
    assert register(world.staff).status_code == 403


def test_the_register_can_be_filtered_and_searched(world):
    other = Resource.objects.create(
        name="Tents", resource_type=Resource.TYPE_FURNITURE, department=world.facilities,
        campus=world.buwaate, total_quantity=5,
    )
    line(world, holder_name="Sarah Namutebi", due=due_on(-3))
    line(world, resource=other, holder_name="David Kato", due=due_on(4))

    def holders(**params):
        return [row["holder"] for row in register(world.head, **params).data["results"]]

    assert holders(status="overdue") == ["Sarah Namutebi"]
    assert holders(campus=world.buwaate.pk) == ["David Kato"]
    assert holders(search="tent") == ["David Kato"]
    assert holders(search="sarah") == ["Sarah Namutebi"]
    assert register(world.head, status="gone").status_code == 400
    assert register(world.head, campus="kibuli").status_code == 400


def test_an_issue_is_found_by_its_code(world):
    allocation = line(world, holder_name="Sarah")

    assert [r["id"] for r in register(world.officer, search=allocation.issue_code).data["results"]] == [allocation.pk]


# ------------------------------------------------------------- recording


def test_an_officer_records_an_issue_and_it_is_out_straight_away(world):
    due = timezone.now() + timedelta(days=2)

    response = issue(world.officer, world.projectors, quantity=3, holder_name="Peter Ouma",
                     holder_department="Academic Affairs", due_at=due.isoformat(), notes="For the lab")

    assert response.status_code == 201, response.data
    assert response.data["status"] == "in_use" and response.data["quantity"] == 3
    assert (response.data["holder"], response.data["holder_department"]) == ("Peter Ouma", "Academic Affairs")
    allocation = ResourceAllocation.objects.get()
    assert allocation.status == ResourceAllocation.STATUS_ISSUED and allocation.service_request is None
    assert allocation.issued_by == world.officer and allocation.notes == "For the lab"


def test_an_issue_with_no_due_time_is_allowed(world):
    assert issue(world.officer, world.projectors).status_code == 201


def test_an_issue_needs_a_name_a_sensible_quantity_and_a_future_due_time(world):
    assert issue(world.officer, world.projectors, holder_name="  ").status_code == 400
    assert issue(world.officer, world.projectors, quantity=0).status_code == 400
    assert issue(world.officer, world.projectors, due_at=(timezone.now() - timedelta(hours=1)).isoformat()).status_code == 400
    assert issue(world.officer, world.projectors, due_at=(timezone.now() + timedelta(days=500)).isoformat()).status_code == 400
    assert ResourceAllocation.objects.count() == 0


def test_only_stock_you_can_see_can_be_issued_and_not_a_venue(world):
    elsewhere = Resource.objects.create(
        name="Tents", resource_type=Resource.TYPE_FURNITURE, department=world.facilities,
        campus=world.buwaate, total_quantity=5,
    )

    assert issue(world.officer, elsewhere).status_code == 400
    assert issue(world.officer, world.hall).status_code == 400
    assert issue(world.head, elsewhere).status_code == 201


def test_an_issue_is_blocked_when_not_enough_is_free(world):
    issue(world.officer, world.projectors, quantity=12)

    response = issue(world.officer, world.projectors, quantity=5)

    assert response.status_code == 409
    assert response.data["capacity"]["free"] == 2 and response.data["capacity"]["can_override"] is False
    assert ResourceAllocation.objects.count() == 1


def test_a_head_or_an_administrator_can_issue_more_than_is_free_with_a_reason(world):
    issue(world.officer, world.projectors, quantity=12)

    refused = issue(world.supervisor, world.projectors, quantity=5, override_reason="Please")
    for who in (world.head, world.admin):
        ok = issue(who, world.projectors, quantity=1, override_reason="Not needed")
        assert ok.status_code == 201 and ok.data["over_capacity"] is False
    over = issue(world.head, world.projectors, quantity=5, override_reason="Sports day needs them")

    assert refused.status_code == 403
    assert over.status_code == 201 and over.data["over_capacity"] is True
    assert over.data["override_reason"] == "Sports day needs them"


def test_units_out_are_no_longer_free_for_a_request(world):
    issue(world.officer, world.projectors, quantity=14)

    assert issue(world.officer, world.projectors, quantity=1).status_code == 409


# ------------------------------------------------------------ returning


def test_a_direct_issue_is_confirmed_back_and_the_units_are_free_again(world):
    made = issue(world.officer, world.projectors, quantity=14)
    allocation = ResourceAllocation.objects.get(pk=made.data["id"])

    response = give_back(world.officer, allocation, condition="good", note="All counted")

    assert response.status_code == 200, response.data
    assert response.data["status"] == "returned" and response.data["condition"] == "GOOD"
    allocation.refresh_from_db()
    assert (allocation.returned_by, allocation.return_note) == (world.officer, "All counted")
    assert issue(world.officer, world.projectors, quantity=14).status_code == 201


def test_a_damaged_return_sends_the_units_for_repair_and_says_which_issue(world):
    allocation = ResourceAllocation.objects.get(pk=issue(world.officer, world.projectors, quantity=2).data["id"])

    give_back(world.officer, allocation, condition="damaged")

    world.projectors.refresh_from_db()
    assert world.projectors.under_repair_quantity == 2
    entry = world.projectors.adjustments.get(kind=ResourceAdjustment.KIND_REPAIR_STARTED)
    assert allocation.issue_code in entry.reason


def test_a_lost_item_leaves_the_stock(world):
    allocation = ResourceAllocation.objects.get(pk=issue(world.officer, world.projectors, quantity=2).data["id"])

    give_back(world.officer, allocation, condition="lost")

    world.projectors.refresh_from_db()
    assert world.projectors.total_quantity == 12


def test_a_return_needs_a_condition(world):
    allocation = ResourceAllocation.objects.get(pk=issue(world.officer, world.projectors).data["id"])

    for body in ({}, {"condition": "shiny"}):
        assert give_back(world.officer, allocation, **body).status_code == 400
    allocation.refresh_from_db()
    assert allocation.status == ResourceAllocation.STATUS_ISSUED


def test_an_item_cannot_be_returned_twice(world):
    allocation = ResourceAllocation.objects.get(pk=issue(world.officer, world.projectors).data["id"])
    give_back(world.officer, allocation, condition="good")

    assert give_back(world.officer, allocation, condition="good").status_code == 400


def test_a_loan_from_a_request_is_returned_by_completing_the_request(world):
    ticket = request_ticket(world)
    allocation = line(world, ticket=ticket, due=due_on(1))

    response = give_back(world.officer, allocation, condition="good")

    assert response.status_code == 400
    assert "Complete the request" in response.data["detail"][0]


def test_a_return_outside_your_scope_is_not_found(world):
    allocation = ResourceAllocation.objects.get(pk=issue(world.officer, world.projectors).data["id"])

    assert give_back(world.ict_officer, allocation, condition="good").status_code == 404
    assert give_back(world.staff, allocation, condition="good").status_code == 403


# ------------------------------------------------- the request's own steps


def test_a_loan_from_a_request_still_goes_through_the_request_steps(world):
<<<<<<< HEAD
    ticket = request_ticket(world, status="OPEN", service_details={"quantity": 2, "return_by": stamp(due_on(7))})
=======
    # Due in a few days, whatever today is: a fixed date turns into "due today"
    # on that one day and fails the check below.
    return_by = (timezone.localtime() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
    ticket = request_ticket(world, status="OPEN", service_details={"quantity": 2, "return_by": return_by})
>>>>>>> e47f46dd008144d8cc5060645a602207cbd1a3f5
    approved = client_for(world.officer).post(
        reverse("ticket-lifecycle", args=[ticket.ticketNumber]),
        {"action": "approve", "resource": world.projectors.pk, "quantity": 2},
        format="json",
    )
    assert approved.status_code == 200, approved.data
    assert register(world.officer).data["results"][0]["status"] == "reserved"

    client_for(world.officer).post(
        reverse("ticket-lifecycle", args=[ticket.ticketNumber]), {"action": "provide"}, format="json"
    )
    assert register(world.officer).data["results"][0]["status"] in ("in_use", "overdue")

    client_for(world.officer).post(
        reverse("ticket-lifecycle", args=[ticket.ticketNumber]),
        {"action": "complete", "summary": "All back in good order.", "condition": "good"},
        format="json",
    )
    assert register(world.officer).data["results"] == []
    assert register(world.officer, include_returned="true").data["results"][0]["status"] == "returned"
