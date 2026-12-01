"""Work orders: the board, who may raise and move them, and their history."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import Campus, Department, Incident, UserProfile, WorkOrder, WorkOrderEvent, Category, Subcategory

pytestmark = pytest.mark.django_db

User = get_user_model()
TODAY = timezone.localdate()


def day(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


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
            "head": make_user("head", "Department Head", None, facilities, "Hana Head"),
            "supervisor": make_user("super", "Department Supervisor", kibuli, facilities, "Sam Super"),
            "officer": make_user("officer", "Campus Action Officer", kibuli, facilities, "Peter Kato"),
            "other_officer": make_user("officer2", "Campus Action Officer", kibuli, facilities, "James Mugisha"),
            "far_officer": make_user("officer3", "Campus Action Officer", buwaate, facilities, "Samuel Tumwine"),
            "ict_officer": make_user("ictoff", "Campus Action Officer", kibuli, ict),
            "staff": make_user("plain", "Staff"),
        },
    )


def make_order(world, title="Replace corridor lighting", **extra):
    fields = dict(
        title=title, department=world.facilities, campus=world.kibuli, location="Primary Block",
        priority=WorkOrder.PRIORITY_NORMAL,
    )
    fields.update(extra)
    return WorkOrder.objects.create(**fields)


def board(user, **params):
    return client_for(user).get(reverse("work-order-list"), params)


def create(user, world, **body):
    payload = {
        "title": "Repair classroom door lock", "department": world.facilities.pk, "campus": world.kibuli.pk,
        "location": "Room P6", "priority": "HIGH", **body,
    }
    return client_for(user).post(reverse("work-order-list"), payload, format="json")


def start(user, order, **body):
    return client_for(user).post(reverse("work-order-start", args=[order.pk]), body, format="json")


def complete(user, order, **body):
    return client_for(user).post(reverse("work-order-complete", args=[order.pk]), body, format="json")


def titles(response, status=None):
    return [row["title"] for row in response.data["results"] if status is None or row["status"] == status]


# ------------------------------------------------------------------ access


@pytest.mark.parametrize("who", ["admin", "head", "supervisor", "officer"])
def test_the_roles_that_run_a_department_can_open_the_board(world, who):
    assert board(getattr(world, who)).status_code == 200


def test_plain_staff_and_signed_out_visitors_are_refused(world):
    assert board(world.staff).status_code == 403
    assert client_for().get(reverse("work-order-list")).status_code in (401, 403)


def test_each_role_sees_only_what_it_may(world):
    make_order(world, "Here")
    make_order(world, "There", campus=world.buwaate)
    make_order(world, "ICT job", department=world.ict)

    def seen(user):
        return sorted(titles(board(user)))

    assert seen(world.admin) == ["Here", "ICT job", "There"]
    assert seen(world.head) == ["Here", "There"]
    assert seen(world.supervisor) == ["Here"]
    assert seen(world.officer) == ["Here"]
    assert seen(world.far_officer) == ["There"]
    assert seen(world.ict_officer) == ["ICT job"]


def test_a_filter_cannot_widen_what_a_role_may_see(world):
    make_order(world, "There", campus=world.buwaate)

    assert board(world.officer, campus=world.buwaate.pk).data["results"] == []


# -------------------------------------------------------------------- board


def test_the_board_groups_by_status_and_counts_what_the_cards_show(world):
    make_order(world, "Open one")
    make_order(world, "Open two", priority=WorkOrder.PRIORITY_URGENT)
    make_order(world, "Working", status=WorkOrder.STATUS_IN_PROGRESS)
    make_order(world, "Done", status=WorkOrder.STATUS_COMPLETED, completed_at=timezone.now())
    make_order(world, "Done but urgent", status=WorkOrder.STATUS_COMPLETED, priority=WorkOrder.PRIORITY_URGENT, completed_at=timezone.now())

    summary = board(world.officer).data["summary"]

    assert summary == {"open": 2, "in_progress": 1, "completed": 2, "urgent": 1, "overdue": 0}


def test_urgent_and_high_count_only_work_still_to_do(world):
    make_order(world, "A", priority=WorkOrder.PRIORITY_HIGH)
    make_order(world, "B", priority=WorkOrder.PRIORITY_URGENT, status=WorkOrder.STATUS_IN_PROGRESS)
    make_order(world, "C", priority=WorkOrder.PRIORITY_LOW)

    assert board(world.officer).data["summary"]["urgent"] == 2


def test_the_most_urgent_comes_first_then_the_soonest_due(world):
    make_order(world, "Low", priority=WorkOrder.PRIORITY_LOW)
    make_order(world, "Normal later", due_date=TODAY + timedelta(days=9))
    make_order(world, "Normal sooner", due_date=TODAY + timedelta(days=2))
    make_order(world, "Normal no date")
    make_order(world, "Urgent", priority=WorkOrder.PRIORITY_URGENT)
    make_order(world, "High", priority=WorkOrder.PRIORITY_HIGH)

    assert titles(board(world.officer)) == [
        "Urgent", "High", "Normal sooner", "Normal later", "Normal no date", "Low",
    ]


def test_work_past_its_due_date_is_overdue_until_it_is_done(world):
    make_order(world, "Late", due_date=TODAY - timedelta(days=2))
    make_order(world, "Today", due_date=TODAY)
    make_order(world, "Late but done", due_date=TODAY - timedelta(days=5),
               status=WorkOrder.STATUS_COMPLETED, completed_at=timezone.now())

    data = board(world.officer).data
    flags = {row["title"]: row["overdue"] for row in data["results"]}

    assert flags == {"Late": True, "Today": False, "Late but done": False}
    assert data["summary"]["overdue"] == 1


def test_finished_work_drops_off_the_board_after_a_month_unless_asked_for(world):
    make_order(world, "Recent", status=WorkOrder.STATUS_COMPLETED, completed_at=timezone.now() - timedelta(days=3))
    make_order(world, "Old", status=WorkOrder.STATUS_COMPLETED, completed_at=timezone.now() - timedelta(days=90))

    assert titles(board(world.officer)) == ["Recent"]
    assert sorted(titles(board(world.officer, completed="all"))) == ["Old", "Recent"]
    assert titles(board(world.officer, completed="7")) == ["Recent"]
    assert board(world.officer, completed="soon").status_code == 400


def test_the_board_can_be_filtered_and_searched(world):
    make_order(world, "Replace corridor lighting", priority=WorkOrder.PRIORITY_HIGH, assignee_name="Peter K.")
    make_order(world, "Repair washroom drainage", location="Boys' Dormitory")
    mine = make_order(world, "Service projector unit", assigned_to=world.officer, assignee_name="Peter Kato")

    assert titles(board(world.officer, priority="high")) == ["Replace corridor lighting"]
    assert titles(board(world.officer, search="drain")) == ["Repair washroom drainage"]
    assert titles(board(world.officer, search="dormitory")) == ["Repair washroom drainage"]
    assert sorted(titles(board(world.officer, search="peter"))) == ["Replace corridor lighting", "Service projector unit"]
    assert titles(board(world.officer, mine="true")) == ["Service projector unit"]
    assert titles(board(world.officer, search=mine.code)) == ["Service projector unit"]
    assert board(world.officer, priority="whenever").status_code == 400
    assert board(world.officer, campus="kibuli").status_code == 400


def test_the_work_orders_of_one_ticket_can_be_listed_whatever_their_age(world):
    make_order(world, "Linked", ticket_number="INC-1")
    make_order(world, "Linked old", ticket_number="inc-1", status=WorkOrder.STATUS_COMPLETED,
               completed_at=timezone.now() - timedelta(days=90))
    make_order(world, "Other ticket", ticket_number="INC-2")
    make_order(world, "No ticket")

    assert sorted(titles(board(world.officer, ticket="INC-1"))) == ["Linked", "Linked old"]
    assert titles(board(world.officer, ticket="INC-9")) == []


def test_a_row_carries_everything_a_card_shows(world):
    order = make_order(world, due_date=TODAY + timedelta(days=3), assignee_name="Peter K.", priority=WorkOrder.PRIORITY_HIGH)

    row = board(world.officer).data["results"][0]

    assert row["code"] == f"WO-{order.pk:04d}"
    assert (row["title"], row["location"], row["campus"]) == ("Replace corridor lighting", "Primary Block", "Kibuli")
    assert (row["priority"], row["priority_label"], row["status"]) == ("HIGH", "High", "OPEN")
    assert row["assignee"] == "Peter K." and row["due_date"] == TODAY + timedelta(days=3)


# ----------------------------------------------------------------- raising


def test_an_officer_raises_a_work_order_and_it_starts_open(world):
    response = create(world.officer, world, due_date=day(3), description="Flickering", assigned_to=world.other_officer.pk)

    assert response.status_code == 201, response.data
    data = response.data
    assert data["status"] == "OPEN" and data["priority"] == "HIGH"
    assert data["assignee"] == "James Mugisha" and data["assignee_id"] == world.other_officer.pk
    assert data["created_by"] == "Peter Kato"
    order = WorkOrder.objects.get()
    assert order.events.filter(kind=WorkOrderEvent.KIND_CREATED).exists()
    assert order.events.filter(kind=WorkOrderEvent.KIND_ASSIGNED).exists()


def test_it_can_be_raised_for_someone_without_an_account(world):
    response = create(world.officer, world, assignee_name="Contractor Joe")

    assert response.status_code == 201
    assert response.data["assignee"] == "Contractor Joe" and response.data["assignee_id"] is None


def test_it_can_be_raised_with_nobody_assigned_yet(world):
    response = create(world.officer, world)

    assert response.status_code == 201 and response.data["assignee"] == ""


def test_the_priority_defaults_to_normal(world):
    payload = {"title": "Paint the wall", "department": world.facilities.pk, "campus": world.kibuli.pk}

    response = client_for(world.officer).post(reverse("work-order-list"), payload, format="json")

    assert response.data["priority"] == "NORMAL"


def test_a_work_order_needs_a_title_a_real_priority_and_a_date_that_is_not_past(world):
    assert create(world.officer, world, title="  ").status_code == 400
    assert create(world.officer, world, priority="WHENEVER").status_code == 400
    assert create(world.officer, world, due_date=day(-1)).status_code == 400
    assert create(world.officer, world, due_date=day(0)).status_code == 201


def test_raising_is_held_to_your_own_department_and_campus(world):
    assert create(world.officer, world, campus=world.buwaate.pk).status_code == 403
    assert create(world.officer, world, department=world.ict.pk).status_code == 403
    assert create(world.supervisor, world, campus=world.buwaate.pk).status_code == 403
    # A head works across the campuses of their own department.
    assert create(world.head, world, campus=world.buwaate.pk).status_code == 201
    assert create(world.head, world, department=world.ict.pk).status_code == 403
    assert create(world.admin, world, department=world.ict.pk, campus=world.buwaate.pk).status_code == 201


def test_it_is_given_only_to_someone_who_works_there(world):
    assert create(world.officer, world, assigned_to=world.ict_officer.pk).status_code == 400
    assert create(world.officer, world, assigned_to=world.far_officer.pk).status_code == 400
    assert create(world.officer, world, assigned_to=world.staff.pk).status_code == 400
    # A head works on every campus of the department.
    assert create(world.officer, world, assigned_to=world.head.pk).status_code == 201


def test_it_can_be_linked_to_a_ticket_in_your_queue(world):
    category = Category.objects.create(department=world.facilities, name="Electrical")
    subcategory = Subcategory.objects.create(category=category, name="Lighting", priority="P3", sla="24 hours")
    Incident.objects.create(
        department=world.facilities, category=category, subcategory=subcategory, campus=world.kibuli,
        title="Broken light", location="Block A", description="x", priority="P3", sla="24 hours",
        status="OPEN", ticket_number="INC-WO-0001",
    )

    ok = create(world.officer, world, ticket_number="INC-WO-0001")
    missing = create(world.officer, world, ticket_number="INC-NOPE-0009")
    elsewhere = create(world.ict_officer, world, department=world.ict.pk, ticket_number="INC-WO-0001")

    assert ok.status_code == 201 and ok.data["ticket_number"] == "INC-WO-0001"
    assert missing.status_code == 400 and "ticket_number" in missing.data
    assert elsewhere.status_code == 400


# ---------------------------------------------------------------- starting


def test_starting_work_moves_it_to_in_progress_and_records_when(world):
    order = make_order(world, assigned_to=world.other_officer, assignee_name="James Mugisha")

    response = start(world.officer, order)

    assert response.status_code == 200, response.data
    order.refresh_from_db()
    assert order.status == WorkOrder.STATUS_IN_PROGRESS and order.started_at is not None
    assert response.data["assignee"] == "James Mugisha"
    assert order.events.filter(kind=WorkOrderEvent.KIND_STARTED).exists()


def test_starting_work_nobody_has_been_given_takes_it_on(world):
    order = make_order(world)

    response = start(world.officer, order)

    assert response.data["assignee"] == "Peter Kato" and response.data["assignee_id"] == world.officer.pk


def test_the_starter_can_name_who_does_it(world):
    order = make_order(world)

    response = start(world.supervisor, order, assigned_to=world.other_officer.pk)

    assert response.data["assignee"] == "James Mugisha"
    assert start(world.supervisor, make_order(world, "Two"), assignee_name="Contractor Joe").data["assignee"] == "Contractor Joe"


def test_work_cannot_be_started_twice_or_after_it_is_done(world):
    order = make_order(world)
    start(world.officer, order)

    assert start(world.officer, order).status_code == 400
    finished = make_order(world, "Finished", status=WorkOrder.STATUS_COMPLETED)
    assert start(world.officer, finished).status_code == 400


# --------------------------------------------------------------- completing


def test_completing_needs_a_note_and_records_who_and_when(world):
    order = make_order(world)
    start(world.officer, order)

    assert complete(world.officer, order).status_code == 400
    assert complete(world.officer, order, note="done").status_code == 400
    response = complete(world.officer, order, note="Replaced the two tubes and tested.")

    assert response.status_code == 200, response.data
    order.refresh_from_db()
    assert order.status == WorkOrder.STATUS_COMPLETED and order.completed_at is not None
    assert order.completed_by == world.officer
    assert order.completion_note == "Replaced the two tubes and tested."
    assert response.data["overdue"] is False


def test_work_must_be_started_before_it_is_completed(world):
    order = make_order(world)

    response = complete(world.officer, order, note="Replaced the two tubes.")

    assert response.status_code == 400
    assert "Start the work first" in response.data["detail"][0]


def test_work_cannot_be_completed_twice(world):
    order = make_order(world)
    start(world.officer, order)
    complete(world.officer, order, note="Replaced the two tubes.")

    assert complete(world.officer, order, note="Replaced them again.").status_code == 400


def test_moving_work_outside_your_scope_is_not_found(world):
    order = make_order(world, campus=world.buwaate)

    assert start(world.officer, order).status_code == 404
    assert complete(world.officer, order, note="Replaced the two tubes.").status_code == 404
    assert start(world.head, order).status_code == 200


# ------------------------------------------------------------------ editing


def edit(user, order, **body):
    return client_for(user).patch(reverse("work-order-detail", args=[order.pk]), body, format="json")


def test_the_details_can_be_changed_until_it_is_completed(world):
    order = make_order(world)

    response = edit(world.officer, order, priority="URGENT", location="Room P6", due_date=day(4))

    assert response.status_code == 200, response.data
    assert (response.data["priority"], response.data["location"]) == ("URGENT", "Room P6")
    entry = order.events.get(kind=WorkOrderEvent.KIND_EDITED)
    assert "priority" in entry.note and "location" in entry.note and "due date" in entry.note


def test_changing_nothing_records_nothing(world):
    order = make_order(world)

    edit(world.officer, order, priority="NORMAL")

    assert not order.events.filter(kind=WorkOrderEvent.KIND_EDITED).exists()


def test_the_work_can_be_given_to_someone_else(world):
    order = make_order(world, assigned_to=world.officer, assignee_name="Peter Kato")

    response = edit(world.supervisor, order, assigned_to=world.other_officer.pk)

    assert response.data["assignee"] == "James Mugisha"
    assert "assignee" in order.events.get(kind=WorkOrderEvent.KIND_EDITED).note
    assert edit(world.supervisor, order, assigned_to=world.ict_officer.pk).status_code == 400


def test_completed_work_is_locked(world):
    order = make_order(world, status=WorkOrder.STATUS_COMPLETED)

    assert edit(world.officer, order, priority="LOW").status_code == 400


def test_the_status_cannot_be_changed_by_an_edit(world):
    order = make_order(world)

    edit(world.officer, order, status="COMPLETED")

    order.refresh_from_db()
    assert order.status == WorkOrder.STATUS_OPEN


def test_the_detail_lists_the_history_newest_first(world):
    order = make_order(world)
    start(world.officer, order)
    complete(world.officer, order, note="Replaced the two tubes and tested.")

    data = client_for(world.officer).get(reverse("work-order-detail", args=[order.pk])).data

    assert [entry["label"] for entry in data["history"]] == ["Completed", "Work started"]
    assert data["history"][0]["note"] == "Replaced the two tubes and tested."
    assert data["history"][0]["actor"] == "Peter Kato"


# ---------------------------------------------------------------- assignees


def assignees(user, department, campus):
    return client_for(user).get(reverse("work-order-assignees"), {"department": department.pk, "campus": campus.pk})


def test_the_people_offered_work_in_that_department_on_that_campus(world):
    names = [p["name"] for p in assignees(world.officer, world.facilities, world.kibuli).data["results"]]

    # Officers and supervisors of the campus, and the head, who covers every campus.
    assert names == ["Hana Head", "James Mugisha", "Peter Kato", "Sam Super"]


def test_nobody_is_offered_outside_your_own_scope(world):
    assert assignees(world.officer, world.facilities, world.buwaate).data["results"] == []
    assert assignees(world.officer, world.ict, world.kibuli).data["results"] == []
    assert len(assignees(world.admin, world.facilities, world.buwaate).data["results"]) == 2


def test_the_people_list_needs_a_department_and_a_campus(world):
    assert client_for(world.officer).get(reverse("work-order-assignees")).status_code == 400
