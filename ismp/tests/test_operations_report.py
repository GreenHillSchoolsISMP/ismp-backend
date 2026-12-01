"""The operations report: who may open it, and that every number is the right one."""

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
NOW = timezone.now()
TODAY = timezone.localdate()
THIS_MONTH = TODAY.replace(day=1)


def make_user(username, role, campus=None, department=None):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(user=user, role=role, campus=campus, department=department, full_name=username.title())
    return user


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user)
    return client


def at(day_offset, hour=12):
    return timezone.make_aware(datetime.combine(TODAY + timedelta(days=day_offset), datetime.min.time())) + timedelta(
        hours=hour
    )


def in_month(day_of_month=1, hour=9, months_back=0):
    """A moment on a given day of the current month, or of a month before it."""
    first = THIS_MONTH
    for _ in range(months_back):
        first = (first - timedelta(days=1)).replace(day=1)
    return timezone.make_aware(datetime.combine(first.replace(day=day_of_month), datetime.min.time())) + timedelta(
        hours=hour
    )


@pytest.fixture
def world():
    facilities = Department.objects.create(name="Facilities Management")
    ict = Department.objects.create(name="ICT")
    kibuli = Campus.objects.create(name="Kibuli")
    buwaate = Campus.objects.create(name="Buwaate")
    return type(
        "World",
        (),
        {
            "facilities": facilities, "ict": ict, "kibuli": kibuli, "buwaate": buwaate,
            "admin": make_user("admin", "Administrator"),
            "head": make_user("head", "Department Head", None, facilities),
            "supervisor": make_user("super", "Department Supervisor", kibuli, facilities),
            "officer": make_user("officer", "Campus Action Officer", kibuli, facilities),
            "ict_head": make_user("icthead", "Department Head", None, ict),
            "staff": make_user("plain", "Staff", kibuli, facilities),
        },
    )


_counter = {"n": 0}


def make_request(world, created=None, **extra):
    _counter["n"] += 1
    fields = dict(
        ticket_type="SERVICE", status="OPEN", ticketNumber=f"REQ-OPS-{_counter['n']:04d}", requester=world.staff,
        department=world.facilities, campus=world.kibuli, category="Furniture & fittings", title="Chairs",
        description="x", reportedBy="Mary",
    )
    fields.update(extra)
    ticket = ServiceRequest.objects.create(**fields)
    if created is not None:
        ServiceRequest.objects.filter(pk=ticket.pk).update(createdAt=created)
        ticket.refresh_from_db()
    return ticket


def make_resource(world, name="Projectors", total=10, **extra):
    fields = dict(
        name=name, resource_type=Resource.TYPE_AV, department=world.facilities, campus=world.kibuli,
        total_quantity=total, custodian=world.officer,
    )
    fields.update(extra)
    return Resource.objects.create(**fields)


def report(user, **params):
    return client_for(user).get(reverse("operations-report"), params)


# ------------------------------------------------------------------ access


@pytest.mark.parametrize("who", ["supervisor", "head", "admin"])
def test_supervisors_heads_and_administrators_can_open_it(world, who):
    assert report(getattr(world, who)).status_code == 200


def test_officers_and_staff_and_visitors_cannot(world):
    assert report(world.officer).status_code == 403
    assert report(world.staff).status_code == 403
    assert client_for().get(reverse("operations-report")).status_code in (401, 403)


def test_each_role_counts_only_its_own_part_of_the_school(world):
    make_request(world)
    make_request(world, campus=world.buwaate)
    make_request(world, department=world.ict)

    def received(user, **params):
        return report(user, **params).data["cards"]["received"]

    assert received(world.supervisor) == 1
    assert received(world.head) == 2
    assert received(world.ict_head) == 1
    assert received(world.admin) == 3
    assert received(world.admin, department=world.ict.pk) == 1
    assert received(world.head, campus=world.buwaate.pk) == 1
    assert received(world.supervisor, campus=world.buwaate.pk) == 1  # a supervisor cannot widen it


def test_the_scope_says_what_may_be_picked(world):
    supervisor = report(world.supervisor).data["scope"]
    head = report(world.head).data["scope"]
    admin = report(world.admin).data["scope"]

    assert (supervisor["can_pick_department"], supervisor["can_pick_campus"]) == (False, False)
    assert (head["can_pick_department"], head["can_pick_campus"]) == (False, True)
    assert (admin["can_pick_department"], admin["can_pick_campus"]) == (True, True)


# ----------------------------------------------------------------- the month


def test_the_report_is_for_this_month_unless_another_is_asked_for(world):
    period = report(world.head).data["period"]

    assert period["month"] == THIS_MONTH.strftime("%Y-%m")
    assert period["is_current"] is True
    assert period["label"] == THIS_MONTH.strftime("%B %Y")


def test_twelve_months_are_offered_newest_first(world):
    options = report(world.head).data["period"]["options"]

    assert len(options) == 12
    assert options[0]["value"] == THIS_MONTH.strftime("%Y-%m")
    assert len({option["value"] for option in options}) == 12


def test_another_month_counts_what_was_made_in_that_month(world):
    make_request(world, created=in_month(5))
    make_request(world, created=in_month(10, months_back=1))
    make_request(world, created=in_month(20, months_back=1))
    last = (THIS_MONTH - timedelta(days=1)).strftime("%Y-%m")

    assert report(world.head).data["cards"]["received"] == 1
    data = report(world.head, month=last).data
    assert data["cards"]["received"] == 2
    assert data["period"]["is_current"] is False


def test_a_month_must_be_a_real_one_that_is_offered(world):
    assert report(world.head, month="next").status_code == 400
    assert report(world.head, month="2999-01").status_code == 400
    assert report(world.head, month="2001-01").status_code == 400


def test_requests_that_were_deleted_are_not_counted(world):
    make_request(world, deleted_at=timezone.now())

    assert report(world.head).data["cards"]["received"] == 0


def test_incidents_are_not_part_of_this_report(world):
    make_request(world, ticket_type="INCIDENT")

    assert report(world.head).data["cards"]["received"] == 0


# ------------------------------------------------------------- fulfilment


def test_a_request_finished_by_the_date_it_was_needed_is_on_time(world):
    make_request(world, created=in_month(2), status="RESOLVED", required_by=in_month(10), resolved_at=in_month(8))

    card = report(world.head).data["cards"]["fulfilment"]

    assert card == {"rate": 100, "on_time": 1, "due": 1}


def test_a_request_finished_late_is_not(world):
    make_request(world, created=in_month(2), status="RESOLVED", required_by=in_month(5), resolved_at=in_month(8))
    make_request(world, created=in_month(2), status="CLOSED", required_by=in_month(10), closed_at=in_month(8))

    card = report(world.head).data["cards"]["fulfilment"]

    assert (card["on_time"], card["due"], card["rate"]) == (1, 2, 50)


def test_a_request_with_no_date_is_on_time_once_it_is_completed(world):
    make_request(world, created=in_month(2), status="RESOLVED", resolved_at=in_month(8))

    assert report(world.head).data["cards"]["fulfilment"]["rate"] == 100


def test_a_request_still_open_after_its_date_counts_against_the_rate(world):
    make_request(world, created=in_month(1), required_by=NOW - timedelta(days=1))
    make_request(world, created=in_month(1), status="RESOLVED", resolved_at=in_month(1, 10))

    card = report(world.head).data["cards"]["fulfilment"]

    assert (card["on_time"], card["due"], card["rate"]) == (1, 2, 50)


def test_a_request_not_yet_due_and_a_declined_one_are_left_out(world):
    make_request(world, required_by=NOW + timedelta(days=5))
    make_request(world, status="CLOSED", declined_at=timezone.now(), required_by=NOW - timedelta(days=2))
    make_request(world)

    card = report(world.head).data["cards"]["fulfilment"]

    assert (card["rate"], card["due"]) == (None, 0)


# ---------------------------------------------------------------- response


def test_response_is_the_time_from_submission_to_the_first_action(world):
    make_request(world, created=in_month(2, 8), accepted_at=in_month(2, 10))
    make_request(world, created=in_month(3, 8), approved_at=in_month(3, 14), accepted_at=in_month(3, 12))
    make_request(world, created=in_month(4, 8))

    card = report(world.head).data["cards"]["response"]

    assert card["answered"] == 2
    assert card["average_hours"] == pytest.approx(3.0)


def test_response_is_unknown_when_nothing_has_been_acted_on(world):
    make_request(world)

    card = report(world.head).data["cards"]["response"]

    assert (card["average_hours"], card["answered"]) == (None, 0)


def test_a_decline_is_a_first_action(world):
    make_request(world, created=in_month(2, 8), declined_at=in_month(2, 9))

    assert report(world.head).data["cards"]["response"]["average_hours"] == pytest.approx(1.0)


# ------------------------------------------------------------ utilisation


def test_utilisation_is_unit_hours_held_over_unit_hours_registered(world):
    projectors = make_resource(world, total=10)
    month_begins = timezone.make_aware(datetime.combine(THIS_MONTH, datetime.min.time()))
    so_far = timezone.now() - month_begins
    # Five of ten projectors, held for the first half of the month so far: a quarter.
    ResourceAllocation.objects.create(
        resource=projectors, quantity=5, status=ResourceAllocation.STATUS_RETURNED,
        starts_at=month_begins, returned_at=month_begins + so_far / 2,
    )

    percent = report(world.head).data["cards"]["utilisation"]["percent"]

    assert abs(percent - 25) <= 1


def test_half_the_stock_out_all_month_is_half(world):
    projectors = make_resource(world, total=10)
    ResourceAllocation.objects.create(
        resource=projectors, quantity=5, status=ResourceAllocation.STATUS_ISSUED,
        starts_at=timezone.make_aware(datetime.combine(THIS_MONTH, datetime.min.time())),
    )

    assert report(world.head).data["cards"]["utilisation"]["percent"] == 50


def test_an_item_still_out_counts_until_now(world):
    chairs = make_resource(world, "Chairs", total=4)
    ResourceAllocation.objects.create(
        resource=chairs, quantity=4, status=ResourceAllocation.STATUS_ISSUED,
        starts_at=timezone.make_aware(datetime.combine(THIS_MONTH, datetime.min.time())),
    )

    assert report(world.head).data["cards"]["utilisation"]["percent"] == 100


def test_utilisation_is_unknown_when_nothing_is_registered(world):
    assert report(world.head).data["cards"]["utilisation"]["percent"] is None


def test_a_cancelled_reservation_holds_nothing(world):
    chairs = make_resource(world, "Chairs", total=4)
    ResourceAllocation.objects.create(
        resource=chairs, quantity=4, status=ResourceAllocation.STATUS_RELEASED,
        starts_at=timezone.make_aware(datetime.combine(THIS_MONTH, datetime.min.time())),
        ends_at=timezone.now(),
    )

    assert report(world.head).data["cards"]["utilisation"]["percent"] == 0


# ------------------------------------------------------------------ volume


def test_volume_is_six_months_ending_with_the_one_shown(world):
    make_request(world, created=in_month(3))
    make_request(world, created=in_month(3))
    make_request(world, created=in_month(5, months_back=2))
    make_request(world, created=in_month(5, months_back=8))

    volume = report(world.head).data["volume"]

    assert len(volume["months"]) == 6
    assert volume["months"][-1]["selected"] is True and volume["months"][-1]["count"] == 2
    assert volume["months"][-3]["count"] == 1
    assert sum(month["count"] for month in volume["months"]) == 3
    assert volume["year"] == THIS_MONTH.year


def test_volume_ends_with_whichever_month_is_picked(world):
    last = (THIS_MONTH - timedelta(days=1)).replace(day=1)

    volume = report(world.head, month=last.strftime("%Y-%m")).data["volume"]

    assert volume["months"][-1]["month"] == last.strftime("%Y-%m")


# ----------------------------------------------------------------- campuses


def test_requests_are_split_by_campus_with_their_share(world):
    for _ in range(3):
        make_request(world, created=in_month(2))
    make_request(world, created=in_month(2), campus=world.buwaate)

    rows = report(world.head).data["campuses"]

    assert rows == [
        {"campus": "Kibuli", "count": 3, "percent": 75},
        {"campus": "Buwaate", "count": 1, "percent": 25},
    ]


def test_a_supervisor_sees_one_campus(world):
    make_request(world, created=in_month(2))
    make_request(world, created=in_month(2), campus=world.buwaate)

    assert [r["campus"] for r in report(world.supervisor).data["campuses"]] == ["Kibuli"]


# --------------------------------------------------------------- categories


def test_each_category_shows_how_many_were_fulfilled(world):
    for _ in range(3):
        make_request(world, created=in_month(2), category="Furniture & fittings")
    make_request(world, created=in_month(2), category="Furniture & fittings", status="RESOLVED", resolved_at=in_month(4))
    make_request(world, created=in_month(2), category="Furniture & fittings", status="RESOLVED", resolved_at=in_month(4))
    make_request(world, created=in_month(2), category="Maintenance", status="CLOSED", closed_at=in_month(4))
    make_request(world, created=in_month(2), category="Maintenance", status="CLOSED", declined_at=in_month(3))

    rows = report(world.head).data["categories"]

    assert rows == [
        {"category": "Furniture & fittings", "requests": 5, "fulfilled": 2, "rate": 40},
        {"category": "Maintenance", "requests": 2, "fulfilled": 1, "rate": 50},
    ]


def test_the_smallest_categories_are_gathered_under_other_services(world):
    for index, count in enumerate((9, 8, 7, 6, 5, 4, 3, 2), start=1):
        for _ in range(count):
            make_request(world, created=in_month(2), category=f"Category {index}")

    rows = report(world.head).data["categories"]

    assert [row["category"] for row in rows][-1] == "Other services"
    assert len(rows) == 7
    assert rows[-1]["requests"] == 5


# ------------------------------------------------------------------ controls


def test_the_controls_count_what_needs_attention_now(world):
    projectors = make_resource(world, total=10, under_repair_quantity=4)
    make_resource(world, "Chairs", total=20, custodian=None)
    make_resource(world, "Tent", total=2, custodian=None, is_active=False)
    WorkOrder.objects.create(title="Late", department=world.facilities, campus=world.kibuli, due_date=TODAY - timedelta(days=2))
    WorkOrder.objects.create(
        title="Late but done", department=world.facilities, campus=world.kibuli,
        due_date=TODAY - timedelta(days=2), status=WorkOrder.STATUS_COMPLETED,
    )
    ResourceAllocation.objects.create(
        resource=projectors, quantity=1, status=ResourceAllocation.STATUS_ISSUED, starts_at=at(-5), ends_at=at(-2)
    )
    make_request(world)
    make_request(world, approved_at=timezone.now())

    controls = {item["key"]: item for item in report(world.head).data["controls"]}

    assert controls["overdue_work_orders"]["count"] == 1
    assert controls["awaiting_approval"]["count"] == 1
    assert controls["in_repair"]["count"] == 4
    assert controls["overdue_loans"]["count"] == 1
    assert controls["no_custodian"]["count"] == 1  # the retired one is not counted
    assert controls["overdue_loans"]["link"] == "/issuance"
    assert list(controls) == ["overdue_work_orders", "awaiting_approval", "in_repair", "overdue_loans", "no_custodian"]


def test_the_controls_do_not_depend_on_the_month_shown(world):
    make_request(world)
    last = (THIS_MONTH - timedelta(days=1)).strftime("%Y-%m")

    now_controls = {i["key"]: i["count"] for i in report(world.head).data["controls"]}
    past_controls = {i["key"]: i["count"] for i in report(world.head, month=last).data["controls"]}

    assert now_controls == past_controls


def test_a_department_with_nothing_yet_still_answers(world):
    data = report(world.ict_head).data

    assert data["cards"]["received"] == 0
    assert data["cards"]["fulfilment"]["rate"] is None
    assert data["campuses"] == [] and data["categories"] == []
    assert {c["count"] for c in data["controls"]} == {0}
