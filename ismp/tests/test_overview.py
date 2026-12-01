"""The overview: who sees it, and that every number on it is the right number."""

from datetime import datetime, timedelta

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
    ServiceRequest,
    UserProfile,
    WorkOrder,
)

pytestmark = pytest.mark.django_db

User = get_user_model()
TODAY = timezone.localdate()


def make_user(username, role, campus=None, department=None, full_name=""):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department, full_name=full_name or username.title()
    )
    return user


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user)
    return client


def at(day_offset, hour=12):
    """A moment on a day counted from today, in the school's time zone."""
    return timezone.make_aware(datetime.combine(TODAY + timedelta(days=day_offset), datetime.min.time())) + timedelta(
        hours=hour
    )


@pytest.fixture
def world():
    facilities = Department.objects.create(name="Facilities Management")
    ict = Department.objects.create(name="ICT")
    admin_dept = Department.objects.create(name="Administration")
    kibuli = Campus.objects.create(name="Kibuli")
    buwaate = Campus.objects.create(name="Buwaate")
    return type(
        "World",
        (),
        {
            "facilities": facilities, "ict": ict, "kibuli": kibuli, "buwaate": buwaate,
            "admin": make_user("admin", "Administrator"),
            "head": make_user("head", "Department Head", None, facilities, "Hana Head"),
            "supervisor": make_user("super", "Department Supervisor", kibuli, facilities),
            "officer": make_user("officer", "Campus Action Officer", kibuli, facilities),
            "far_officer": make_user("officer2", "Campus Action Officer", buwaate, facilities),
            "ict_officer": make_user("ictoff", "Campus Action Officer", kibuli, ict),
            "staff": make_user("plain", "Staff", kibuli, admin_dept, "Mary Akello"),
        },
    )


_counter = {"n": 0}


def make_request(world, **extra):
    _counter["n"] += 1
    fields = dict(
        ticket_type="SERVICE", status="OPEN", ticketNumber=f"REQ-OV-{_counter['n']:04d}", requester=world.staff,
        department=world.facilities, campus=world.kibuli, category="Furniture & fittings", title="Chairs",
        description="x", reportedBy="Mary Akello",
    )
    fields.update(extra)
    return ServiceRequest.objects.create(**fields)


def backdate(ticket, **fields):
    """Set timestamps that are filled in by the system on save."""
    ServiceRequest.objects.filter(pk=ticket.pk).update(**fields)
    ticket.refresh_from_db()
    return ticket


def make_resource(world, name="Projectors", total=10, **extra):
    fields = dict(
        name=name, resource_type=Resource.TYPE_AV, department=world.facilities, campus=world.kibuli,
        total_quantity=total,
    )
    fields.update(extra)
    return Resource.objects.create(**fields)


def hold(resource, quantity=1, status=ResourceAllocation.STATUS_ISSUED, starts=None, ends=None, **extra):
    return ResourceAllocation.objects.create(
        resource=resource, quantity=quantity, status=status, starts_at=starts or at(-1), ends_at=ends, **extra
    )


def make_order(world, title="Replace lighting", **extra):
    fields = dict(title=title, department=world.facilities, campus=world.kibuli)
    fields.update(extra)
    return WorkOrder.objects.create(**fields)


def overview(user, **params):
    return client_for(user).get(reverse("overview"), params)


# ------------------------------------------------------------------ access


@pytest.mark.parametrize("who", ["admin", "head", "supervisor", "officer"])
def test_the_roles_that_run_a_department_can_open_it(world, who):
    assert overview(getattr(world, who)).status_code == 200


def test_plain_staff_and_signed_out_visitors_are_refused(world):
    assert overview(world.staff).status_code == 403
    assert client_for().get(reverse("overview")).status_code in (401, 403)


def test_a_role_sees_only_its_own_part_of_the_school(world):
    make_request(world)
    make_request(world, campus=world.buwaate)
    make_request(world, department=world.ict)

    def awaiting(user, **params):
        return overview(user, **params).data["cards"]["awaiting"]["count"]

    assert awaiting(world.officer) == 1
    assert awaiting(world.supervisor) == 1
    assert awaiting(world.far_officer) == 1
    assert awaiting(world.head) == 2
    assert awaiting(world.admin) == 3
    assert awaiting(world.ict_officer) == 1


def test_an_administrator_can_pick_a_department_and_a_campus(world):
    make_request(world)
    make_request(world, campus=world.buwaate)
    make_request(world, department=world.ict)

    def awaiting(**params):
        return overview(world.admin, **params).data["cards"]["awaiting"]["count"]

    assert awaiting(department=world.facilities.pk) == 2
    assert awaiting(department=world.ict.pk) == 1
    assert awaiting(department=world.facilities.pk, campus=world.buwaate.pk) == 1


def test_a_head_can_pick_a_campus_but_not_another_department(world):
    make_request(world)
    make_request(world, campus=world.buwaate)
    make_request(world, department=world.ict)

    def awaiting(**params):
        return overview(world.head, **params).data["cards"]["awaiting"]["count"]

    assert awaiting(campus=world.buwaate.pk) == 1
    assert awaiting(department=world.ict.pk) == 2


def test_an_officer_cannot_widen_what_they_see(world):
    make_request(world, campus=world.buwaate)

    data = overview(world.officer, campus=world.buwaate.pk, department=world.ict.pk).data

    assert data["cards"]["awaiting"]["count"] == 0


def test_a_filter_must_be_a_number(world):
    assert overview(world.admin, department="ict").status_code == 400
    assert overview(world.admin, campus="kibuli").status_code == 400


def test_the_scope_says_where_the_numbers_come_from_and_what_may_be_picked(world):
    officer = overview(world.officer).data["scope"]
    head = overview(world.head).data["scope"]
    admin = overview(world.admin).data["scope"]
    picked = overview(world.admin, department=world.ict.pk, campus=world.buwaate.pk).data["scope"]

    assert (officer["department"], officer["campus"]) == ("Facilities Management", "Kibuli")
    assert (officer["can_pick_department"], officer["can_pick_campus"]) == (False, False)
    assert (head["department"], head["campus"]) == ("Facilities Management", None)
    assert (head["can_pick_department"], head["can_pick_campus"]) == (False, True)
    assert (admin["department"], admin["campus"]) == (None, None)
    assert (admin["can_pick_department"], admin["can_pick_campus"]) == (True, True)
    assert (picked["department"], picked["campus"]) == ("ICT", "Buwaate")


# ------------------------------------------------------------- the four cards


def test_awaiting_action_counts_requests_nobody_has_decided(world):
    make_request(world)
    make_request(world, approved_at=timezone.now())
    make_request(world, declined_at=timezone.now())
    make_request(world, status="RESOLVED")
    make_request(world, status="CLOSED")
    make_request(world, ticket_type="INCIDENT")

    assert overview(world.officer).data["cards"]["awaiting"]["count"] == 1


def test_a_request_needed_within_two_days_counts_as_soon(world):
    make_request(world, required_by=timezone.now() + timedelta(hours=10))
    make_request(world, required_by=timezone.now() - timedelta(days=1))
    make_request(world, required_by=timezone.now() + timedelta(days=5))
    make_request(world)

    card = overview(world.officer).data["cards"]["awaiting"]

    assert (card["count"], card["soon"]) == (4, 2)


def test_work_orders_count_what_is_still_to_do(world):
    make_order(world, "Open")
    make_order(world, "Working", status=WorkOrder.STATUS_IN_PROGRESS)
    make_order(world, "Done", status=WorkOrder.STATUS_COMPLETED, completed_at=timezone.now())
    make_order(world, "Today", due_date=TODAY)
    make_order(world, "Tomorrow", due_date=TODAY + timedelta(days=1))
    make_order(world, "Next week", due_date=TODAY + timedelta(days=7))
    make_order(world, "Late", due_date=TODAY - timedelta(days=2))
    make_order(world, "Late but done", due_date=TODAY - timedelta(days=2), status=WorkOrder.STATUS_COMPLETED)
    make_order(world, "Elsewhere", campus=world.buwaate)

    card = overview(world.officer).data["cards"]["work_orders"]

    assert (card["open"], card["due_by_tomorrow"], card["overdue"]) == (6, 2, 1)


def test_utilisation_is_what_is_out_against_what_is_registered(world):
    projectors = make_resource(world, total=10)
    make_resource(world, "Chairs", total=30)
    hold(projectors, 4)
    hold(projectors, 2, status=ResourceAllocation.STATUS_RETURNED)

    card = overview(world.officer).data["cards"]["utilisation"]

    assert (card["allocated"], card["total"], card["percent"]) == (4, 40, 10)


def test_utilisation_is_unknown_when_nothing_is_registered(world):
    card = overview(world.officer).data["cards"]["utilisation"]

    assert (card["percent"], card["allocated"], card["total"]) == (None, 0, 0)


def test_retired_resources_are_left_out_of_utilisation(world):
    make_resource(world, "Old", total=100, is_active=False)

    assert overview(world.officer).data["cards"]["utilisation"]["total"] == 0


def test_returns_count_what_is_overdue_and_what_is_due_today(world):
    projectors = make_resource(world)
    hold(projectors, 1, ends=at(-2))
    hold(projectors, 1, ends=at(0, 18))
    hold(projectors, 1, ends=at(3))
    hold(projectors, 1, status=ResourceAllocation.STATUS_RESERVED, starts=at(2), ends=at(4))
    hold(projectors, 1, status=ResourceAllocation.STATUS_RETURNED, ends=at(-5))

    card = overview(world.officer).data["cards"]["returns"]

    assert card == {"due": 2, "overdue": 1, "due_today": 1}


def test_a_venue_is_booked_not_lent_so_it_is_never_a_return(world):
    hall = make_resource(world, "Hall", total=1, is_bookable=True)
    hold(hall, 1, ends=at(-2))

    assert overview(world.officer).data["cards"]["returns"]["due"] == 0


# ---------------------------------------------------------------- the activity


def test_activity_has_one_point_a_day_for_the_period_asked_for(world):
    assert len(overview(world.officer).data["activity"]["points"]) == 7
    month = overview(world.officer, days=30).data["activity"]
    assert (month["days"], len(month["points"])) == (30, 30)
    assert month["points"][-1]["date"] == TODAY.isoformat()
    assert overview(world.officer, days=14).status_code == 400


def test_a_request_is_received_on_the_day_it_was_made(world):
    make_request(world)
    old = make_request(world)
    backdate(old, createdAt=at(-3))

    points = {p["date"]: p for p in overview(world.officer).data["activity"]["points"]}

    assert points[TODAY.isoformat()]["received"] == 1
    assert points[(TODAY - timedelta(days=3)).isoformat()]["received"] == 1


def test_a_request_is_completed_on_the_day_it_was_finished_not_made(world):
    done = make_request(world, status="RESOLVED", resolved_at=at(-1))
    backdate(done, createdAt=at(-4))

    points = {p["date"]: p for p in overview(world.officer).data["activity"]["points"]}

    assert points[(TODAY - timedelta(days=4)).isoformat()] == {
        "date": (TODAY - timedelta(days=4)).isoformat(),
        "label": points[(TODAY - timedelta(days=4)).isoformat()]["label"],
        "received": 1,
        "completed": 0,
    }
    assert points[(TODAY - timedelta(days=1)).isoformat()]["completed"] == 1


def test_a_declined_request_was_never_completed(world):
    make_request(world, status="CLOSED", closed_at=at(-1), declined_at=at(-1))

    points = overview(world.officer).data["activity"]["points"]

    assert sum(p["completed"] for p in points) == 0


def test_requests_outside_the_period_are_not_drawn(world):
    old = make_request(world)
    backdate(old, createdAt=at(-20))

    assert sum(p["received"] for p in overview(world.officer).data["activity"]["points"]) == 0
    assert sum(p["received"] for p in overview(world.officer, days=30).data["activity"]["points"]) == 1


# ----------------------------------------------------------------- the mix


def test_the_mix_is_this_months_requests_by_category(world):
    for _ in range(3):
        make_request(world, category="Furniture & fittings")
    make_request(world, category="Maintenance")
    last_month = make_request(world, category="Cleaning")
    backdate(last_month, createdAt=timezone.now() - timedelta(days=62))

    mix = overview(world.officer).data["mix"]

    assert mix["total"] == 4
    assert [(i["label"], i["count"], i["percent"]) for i in mix["items"]] == [
        ("Furniture & fittings", 3, 75),
        ("Maintenance", 1, 25),
    ]


def test_the_mix_keeps_the_biggest_five_and_gathers_the_rest_under_other(world):
    for index, count in enumerate((6, 5, 4, 3, 2, 1, 1), start=1):
        for _ in range(count):
            make_request(world, category=f"Category {index}")

    items = overview(world.officer).data["mix"]["items"]

    assert [i["label"] for i in items] == [
        "Category 1", "Category 2", "Category 3", "Category 4", "Category 5", "Other",
    ]
    assert items[-1]["count"] == 2


def test_the_mix_is_empty_when_there_were_no_requests(world):
    assert overview(world.officer).data["mix"] == {"total": 0, "items": []}


# --------------------------------------------------------------- attention


def test_requests_needing_action_come_soonest_needed_first(world):
    make_request(world, title="No date")
    make_request(world, title="Later", required_by=timezone.now() + timedelta(days=9))
    make_request(world, title="Soon", required_by=timezone.now() + timedelta(hours=5))
    make_request(world, title="Late", required_by=timezone.now() - timedelta(days=1))
    make_request(world, title="Approved", approved_at=timezone.now())

    rows = overview(world.officer).data["attention"]

    assert [row["title"] for row in rows] == ["Late", "Soon", "Later", "No date"]
    assert [row["needed"] for row in rows] == ["overdue", "soon", "later", "none"]


def test_only_a_handful_of_requests_are_listed(world):
    for number in range(8):
        make_request(world, title=f"Request {number}")

    assert len(overview(world.officer).data["attention"]) == 5


def test_a_request_row_carries_what_the_table_shows(world):
    ticket = make_request(world, title="Classroom chairs", required_by=timezone.now() + timedelta(days=3))

    row = overview(world.officer).data["attention"][0]

    assert row["ticket_number"] == ticket.ticketNumber
    assert (row["title"], row["category"], row["requested_by"]) == ("Classroom chairs", "Furniture & fittings", "Mary Akello")
    assert (row["requester_department"], row["campus"], row["stage"]) == ("Administration", "Kibuli", "pending")


# ---------------------------------------------------------------- bookings


def test_the_next_bookings_of_venues_come_in_time_order(world):
    hall = make_resource(world, "Assembly hall", total=1, is_bookable=True)
    stock = make_resource(world, "Projectors")
    hold(hall, 1, status=ResourceAllocation.STATUS_RESERVED, starts=at(3), ends=at(3, 14), title="Parents meeting")
    hold(hall, 1, status=ResourceAllocation.STATUS_RESERVED, starts=at(1), ends=at(1, 14), title="Staff briefing")
    hold(hall, 1, status=ResourceAllocation.STATUS_RESERVED, starts=at(-3), ends=at(-3, 14), title="Gone")
    hold(hall, 1, status=ResourceAllocation.STATUS_RETURNED, starts=at(2), ends=at(2, 14), title="Cancelled")
    hold(stock, 2, status=ResourceAllocation.STATUS_RESERVED, starts=at(2), ends=at(4), title="Not a booking")

    rows = overview(world.officer).data["bookings"]

    assert [row["title"] for row in rows] == ["Staff briefing", "Parents meeting"]
    assert (rows[0]["resource"], rows[0]["campus"]) == ("Assembly hall", "Kibuli")


def test_only_five_bookings_are_listed(world):
    hall = make_resource(world, "Assembly hall", total=1, is_bookable=True)
    for number in range(7):
        hold(hall, 1, status=ResourceAllocation.STATUS_RESERVED, starts=at(number + 1), ends=at(number + 1, 14))

    assert len(overview(world.officer).data["bookings"]) == 5


# ------------------------------------------------------------------ alerts


def test_an_overdue_return_is_an_alert(world):
    projectors = make_resource(world)
    loan = hold(projectors, 1, ends=at(-3))

    alerts = overview(world.officer).data["alerts"]

    assert alerts[0] == {
        "kind": "overdue_return",
        "label": "Overdue return · Projectors",
        "detail": f"{loan.issue_code} · Kibuli",
        "link": "/issuance",
    }


def test_an_overdue_work_order_is_an_alert(world):
    order = make_order(world, "Corridor lighting", due_date=TODAY - timedelta(days=1))

    alerts = overview(world.officer).data["alerts"]

    assert alerts == [
        {
            "kind": "overdue_work_order",
            "label": "Work order overdue · Corridor lighting",
            "detail": f"{order.code} · Kibuli",
            "link": "/work-orders",
        }
    ]


def test_stock_that_is_nearly_all_out_is_a_capacity_alert(world):
    projectors = make_resource(world, total=10)
    make_resource(world, "Chairs", total=100)
    hold(projectors, 9, ends=at(5))

    alerts = overview(world.officer).data["alerts"]

    assert [a["kind"] for a in alerts] == ["capacity"]
    assert alerts[0]["label"] == "Capacity watch · Projectors"
    assert alerts[0]["detail"] == "Only 1 available across registered units"
    assert alerts[0]["link"] == f"/resources/{projectors.pk}"


def test_nothing_alarming_means_no_alerts(world):
    make_resource(world, total=10)

    assert overview(world.officer).data["alerts"] == []


def test_a_few_alerts_of_each_kind_are_shown_not_all_of_them(world):
    for number in range(4):
        make_order(world, f"Job {number}", due_date=TODAY - timedelta(days=number + 1))

    assert len(overview(world.officer).data["alerts"]) == 2


# ----------------------------------------------------------------- badges


def test_the_menu_badges_match_the_cards(world):
    make_request(world)
    make_request(world)
    make_order(world)
    make_order(world, "Working", status=WorkOrder.STATUS_IN_PROGRESS)

    data = overview(world.officer).data

    assert data["badges"] == {"service_requests": 2, "work_orders": 2}


def test_a_department_with_nothing_yet_still_answers(world):
    data = overview(world.ict_officer).data

    assert data["cards"]["awaiting"] == {"count": 0, "soon": 0}
    assert data["cards"]["utilisation"]["percent"] is None
    assert (data["attention"], data["bookings"], data["alerts"]) == ([], [], [])
    assert data["scope"]["department"] == "ICT"
