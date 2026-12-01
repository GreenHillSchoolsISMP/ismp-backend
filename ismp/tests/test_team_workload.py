"""Team workload: who may see it, and that every number is counted right.

The factories create their own campuses, departments and officers with "TW"
names so they cannot collide with seeded data.
"""

import itertools
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp import team_workload
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ResolverAvailability,
    Service,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db

_counter = itertools.count(1)


# -------------------------------------------------------------- factories


def make_user(role, campus=None, department=None, name=None, active=True, with_profile=True):
    n = next(_counter)
    user = get_user_model().objects.create(
        username=f"tw-user-{n}", email=f"tw{n}@greenhill.test", is_active=active
    )
    if with_profile:
        UserProfile.objects.update_or_create(
            user=user,
            defaults={
                "role": role,
                "campus": campus,
                "department": department,
                "full_name": name or f"Officer {n}",
            },
        )
    return user


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user=user)
    return client


def incident(world, officer, status="OPEN", department=None, campus=None, **extra):
    department = department or world.ict
    n = next(_counter)
    category, subcategory = world.catalogue[department.pk]
    fields = {
        "campus": campus or world.campus_a,
        "department": department,
        "category": category,
        "subcategory": subcategory,
        "title": f"Incident {n}",
        "location": "Room 1",
        "description": "Broken",
        "priority": "P3",
        "sla": "24 hours",
        "ticket_number": f"TW-INC-{n}",
        "status": status,
        "assigned_to": officer,
    }
    fields.update(extra)
    return Incident.objects.create(**fields)


def request_(world, officer, status="OPEN", department=None, campus=None, **extra):
    department = department or world.ict
    n = next(_counter)
    fields = {
        "ticket_type": "SERVICE",
        "campus": campus or world.campus_a,
        "department": department,
        "service": world.services[department.pk],
        "category": "Software request",
        "title": f"Request {n}",
        "description": "Please install",
        "reportedBy": "Requester",
        "status": status,
        "assigned_to": officer,
    }
    fields.update(extra)
    return ServiceRequest.objects.create(**fields)


def backdate(ticket, days):
    field = "createdAt" if isinstance(ticket, ServiceRequest) else "created_at"
    type(ticket).objects.filter(pk=ticket.pk).update(
        **{field: timezone.now() - timedelta(days=days)}
    )


def finish(ticket, days_ago=0, status="RESOLVED"):
    """Mark a ticket resolved `days_ago` days ago."""
    type(ticket).objects.filter(pk=ticket.pk).update(
        status=status, resolved_at=timezone.now() - timedelta(days=days_ago)
    )


def overdue(ticket):
    """Give a ticket an SLA clock that is running and already past its deadline."""
    type(ticket).objects.filter(pk=ticket.pk).update(
        sla_due_at=timezone.now() - timedelta(days=3),
        sla_target_minutes=60,
        sla_clock_started_at=timezone.now() - timedelta(days=5),
    )


@pytest.fixture
def world():
    ict = Department.objects.create(name="TW ICT")
    facilities = Department.objects.create(name="TW Facilities")
    catalogue, services = {}, {}
    for department in (ict, facilities):
        category = Category.objects.create(department=department, name=f"TW {department.name} cat")
        subcategory = Subcategory.objects.create(
            category=category, name=f"TW {department.name} sub", priority="P3"
        )
        catalogue[department.pk] = (category, subcategory)
        services[department.pk] = Service.objects.create(
            department=department, name=f"TW {department.name} service"
        )
    campus_a = Campus.objects.create(name="TW Kibuli")
    campus_b = Campus.objects.create(name="TW Entebbe")
    return SimpleNamespace(
        ict=ict,
        facilities=facilities,
        campus_a=campus_a,
        campus_b=campus_b,
        catalogue=catalogue,
        services=services,
        admin=make_user("Administrator", name="Ada Admin"),
        head=make_user("Department Head", None, ict, name="Hana Head"),
        officer=make_user("Campus Action Officer", campus_a, ict, name="Olivia Officer"),
    )


def get(user, **params):
    return client_for(user).get(reverse("team-workload"), params)


def row_of(response, officer):
    return next(row for row in response.data["officers"] if row["id"] == officer.pk)


def names(response):
    return [row["name"] for row in response.data["officers"]]


# ------------------------------------------------------------------ access


def test_an_administrator_may_open_it(world):
    assert get(world.admin).status_code == 200


def test_a_department_head_may_open_it(world):
    assert get(world.head).status_code == 200


@pytest.mark.parametrize(
    "role",
    ["Campus Action Officer", "Department Supervisor", "Staff", "Teacher", "Student", "Parent"],
)
def test_everyone_else_is_refused(world, role):
    user = make_user(role, world.campus_a, world.ict)

    assert get(user).status_code == 403


def test_a_signed_out_visitor_is_refused(world):
    assert client_for().get(reverse("team-workload")).status_code in (401, 403)


def test_a_user_without_a_profile_is_refused(world):
    assert get(make_user("Administrator", with_profile=False)).status_code == 403


def test_a_department_head_with_no_department_is_refused(world):
    """Failing closed: a head with no department must not see everything."""
    assert get(make_user("Department Head", None, None)).status_code == 403


# ---------------------------------------------------------------- counting


def test_open_tickets_are_counted_separately_for_incidents_and_requests(world):
    officer = world.officer
    incident(world, officer, "OPEN")
    incident(world, officer, "IN_PROGRESS")
    incident(world, officer, "PENDING_PARTS")
    request_(world, officer, "SUBMITTED")
    request_(world, officer, "PENDING_APPROVAL")
    # Finished tickets are not on the desk any more.
    finish(incident(world, officer), 1)
    finish(request_(world, officer), 1, status="CLOSED")

    row = row_of(get(world.admin), officer)

    assert row["open"] == {"incidents": 3, "service_requests": 2, "total": 5}


def test_a_deleted_ticket_is_not_counted(world):
    incident(world, world.officer)
    gone = incident(world, world.officer)
    Incident.objects.filter(pk=gone.pk).update(deleted_at=timezone.now())

    assert row_of(get(world.admin), world.officer)["open"]["incidents"] == 1


def test_tickets_that_wait_for_acceptance_are_counted(world):
    incident(world, world.officer)
    incident(world, world.officer, accepted_at=timezone.now())
    request_(world, world.officer)

    row = row_of(get(world.admin), world.officer)

    assert row["awaiting_acceptance"] == {"incidents": 1, "service_requests": 1, "total": 2}
    assert row["open"]["total"] == 3


def test_an_officer_with_nothing_assigned_is_listed_with_zeros(world):
    row = row_of(get(world.admin), world.officer)

    assert row["open"]["total"] == 0
    assert row["completed"]["total"] == 0
    assert row["avg_resolution_hours"]["overall"] is None


def test_other_peoples_tickets_do_not_count_for_an_officer(world):
    other = make_user("Campus Action Officer", world.campus_a, world.ict)
    incident(world, other)

    assert row_of(get(world.admin), world.officer)["open"]["total"] == 0
    assert row_of(get(world.admin), other)["open"]["total"] == 1


def test_a_busier_officer_comes_first(world):
    busy = make_user("Campus Action Officer", world.campus_a, world.ict, name="Zed Busy")
    for _ in range(3):
        incident(world, busy)
    incident(world, world.officer)

    assert names(get(world.admin))[:2] == ["Zed Busy", "Olivia Officer"]


# ----------------------------------------------------------------- overdue


def test_overdue_counts_only_running_clocks_past_their_deadline(world):
    officer = world.officer
    late_incident = incident(world, officer)
    late_request = request_(world, officer)
    overdue(late_incident)
    overdue(late_request)
    # Not late: its deadline is still ahead.
    fine = incident(world, officer)
    Incident.objects.filter(pk=fine.pk).update(
        sla_due_at=timezone.now() + timedelta(days=2), sla_target_minutes=600
    )
    # Not late: the clock is paused, however old its deadline is.
    paused = incident(world, officer)
    overdue(paused)
    Incident.objects.filter(pk=paused.pk).update(
        sla_paused_at=timezone.now(), sla_remaining_seconds=600
    )
    # Not late: it is already finished.
    done = incident(world, officer)
    overdue(done)
    finish(done)

    row = row_of(get(world.admin), officer)

    assert row["overdue"] == {"incidents": 1, "service_requests": 1, "total": 2}


# --------------------------------------------------------------- completed


def test_completed_tickets_follow_the_chosen_period(world):
    officer = world.officer
    finish(incident(world, officer), 2)
    finish(incident(world, officer), 20)
    finish(request_(world, officer), 60, status="CLOSED")
    finish(request_(world, officer), 400, status="CLOSED")

    def completed(**params):
        return row_of(get(world.admin, **params), officer)["completed"]

    assert completed(period="7") == {"incidents": 1, "service_requests": 0, "total": 1}
    # The default is 30 days.
    assert completed() == {"incidents": 2, "service_requests": 0, "total": 2}
    assert completed(period="90") == {"incidents": 2, "service_requests": 1, "total": 3}
    assert completed(period="all") == {"incidents": 2, "service_requests": 2, "total": 4}


def test_an_unknown_period_is_refused(world):
    response = get(world.admin, period="forever")

    assert response.status_code == 400
    assert "period" in response.data


def test_the_average_time_to_resolve_is_worked_out(world):
    officer = world.officer
    first = incident(world, officer)
    backdate(first, 3)
    finish(first, 1)  # filed 3 days ago, resolved 1 day ago: 48 hours
    second = incident(world, officer)
    backdate(second, 5)
    finish(second, 1)  # 96 hours

    row = row_of(get(world.admin, period="all"), officer)

    assert row["avg_resolution_hours"]["incidents"] == pytest.approx(72, abs=0.2)
    assert row["avg_resolution_hours"]["service_requests"] is None
    assert row["avg_resolution_hours"]["overall"] == pytest.approx(72, abs=0.2)


def test_the_overall_average_weighs_each_kind_by_its_tickets(world):
    officer = world.officer
    for _ in range(3):  # three incidents at 24 hours
        ticket = incident(world, officer)
        backdate(ticket, 2)
        finish(ticket, 1)
    ticket = request_(world, officer)  # one request at 96 hours
    backdate(ticket, 5)
    finish(ticket, 1)

    row = row_of(get(world.admin, period="all"), officer)

    assert row["avg_resolution_hours"]["overall"] == pytest.approx(42, abs=0.3)


# ----------------------------------------------------- availability and cap


def test_availability_and_the_ticket_cap_are_shown(world):
    unavailable = make_user("Campus Action Officer", world.campus_a, world.ict, name="Una Away")
    ResolverAvailability.objects.create(user=unavailable, is_available=False, ticket_cap=2)
    incident(world, unavailable)
    incident(world, unavailable)

    response = get(world.admin)

    assert row_of(response, unavailable)["is_available"] is False
    assert row_of(response, unavailable)["ticket_cap"] == 2
    assert row_of(response, unavailable)["at_cap"] is True
    # No availability row means available, with no cap.
    assert row_of(response, world.officer)["is_available"] is True
    assert row_of(response, world.officer)["ticket_cap"] is None
    assert row_of(response, world.officer)["at_cap"] is False
    assert response.data["summary"]["available"] == 1
    assert response.data["summary"]["at_cap"] == 1


# --------------------------------------------------------------- who is listed


def test_only_active_campus_action_officers_are_listed(world):
    make_user("Department Supervisor", world.campus_a, world.ict, name="Sam Supervisor")
    make_user("Staff", world.campus_a, world.ict, name="Stan Staff")
    make_user("Campus Action Officer", world.campus_a, world.ict, name="Ina Inactive", active=False)

    assert names(get(world.admin)) == ["Olivia Officer"]


def test_an_administrator_sees_every_campus_and_department(world):
    other_dept = make_user("Campus Action Officer", world.campus_b, world.facilities, name="Fay Facilities")
    other_campus = make_user("Campus Action Officer", world.campus_b, world.ict, name="Eve Entebbe")

    response = get(world.admin)

    assert set(names(response)) == {"Olivia Officer", "Fay Facilities", "Eve Entebbe"}
    assert row_of(response, other_dept)["campus"] == "TW Entebbe"
    assert row_of(response, other_dept)["department"] == "TW Facilities"
    assert response.data["scope"]["department_id"] is None


def test_a_department_head_sees_only_their_own_department_on_every_campus(world):
    entebbe = make_user("Campus Action Officer", world.campus_b, world.ict, name="Eve Entebbe")
    facilities = make_user("Campus Action Officer", world.campus_a, world.facilities, name="Fay Facilities")
    incident(world, facilities, department=world.facilities)

    response = get(world.head)

    assert set(names(response)) == {"Olivia Officer", "Eve Entebbe"}
    assert row_of(response, entebbe)["campus"] == "TW Entebbe"
    assert response.data["scope"]["department_id"] == world.ict.pk
    assert response.data["scope"]["department"] == "TW ICT"


def test_a_head_cannot_widen_their_view_with_a_filter(world):
    make_user("Campus Action Officer", world.campus_a, world.facilities, name="Fay Facilities")

    asked_for_facilities = get(world.head, department=world.facilities.pk)

    assert asked_for_facilities.status_code == 200
    assert names(asked_for_facilities) == []


# ------------------------------------------------------------------ filters


def test_the_list_can_be_narrowed(world):
    away = make_user("Campus Action Officer", world.campus_b, world.facilities, name="Una Away")
    ResolverAvailability.objects.create(user=away, is_available=False)

    assert names(get(world.admin, campus=world.campus_b.pk)) == ["Una Away"]
    assert names(get(world.admin, department=world.facilities.pk)) == ["Una Away"]
    assert names(get(world.admin, available="false")) == ["Una Away"]
    assert names(get(world.admin, available="true")) == ["Olivia Officer"]
    assert names(get(world.admin, search="oliv")) == ["Olivia Officer"]
    assert names(get(world.admin, search=away.email)) == ["Una Away"]
    assert names(get(world.admin, search="nobody")) == []


def test_a_filter_that_is_not_a_number_is_refused(world):
    assert get(world.admin, campus="north").status_code == 400


# ------------------------------------------------------------------- summary


def test_the_summary_adds_up_the_officers(world):
    second = make_user("Campus Action Officer", world.campus_b, world.ict, name="Eve Entebbe")
    incident(world, world.officer)
    request_(world, world.officer)
    request_(world, second)
    overdue(incident(world, second))
    finish(incident(world, second), 1)

    summary = get(world.admin).data["summary"]

    assert summary["officers"] == 2
    assert summary["open"] == {"incidents": 2, "service_requests": 2, "total": 4}
    assert summary["overdue"] == {"incidents": 1, "service_requests": 0, "total": 1}
    assert summary["completed"] == {"incidents": 1, "service_requests": 0, "total": 1}


def test_tickets_nobody_has_picked_up_are_counted_apart(world):
    incident(world, None)
    request_(world, None)
    request_(world, None)
    # Finished, or already someone's, do not count as unassigned.
    finish(incident(world, None), 1)
    incident(world, world.officer)

    unassigned = get(world.admin).data["summary"]["unassigned"]

    assert unassigned == {"incidents": 1, "service_requests": 2, "total": 3}


def test_a_head_is_told_only_about_their_own_departments_unassigned_tickets(world):
    incident(world, None)
    incident(world, None, department=world.facilities)
    request_(world, None, department=world.facilities)

    assert get(world.head).data["summary"]["unassigned"] == {
        "incidents": 1,
        "service_requests": 0,
        "total": 1,
    }
    assert get(world.admin).data["summary"]["unassigned"]["total"] == 3


def test_a_head_is_told_only_about_their_own_departments_numbers(world):
    facilities = make_user("Campus Action Officer", world.campus_a, world.facilities)
    for _ in range(4):
        incident(world, facilities, department=world.facilities)
    incident(world, world.officer)

    assert get(world.head).data["summary"]["open"]["total"] == 1
    assert get(world.admin).data["summary"]["open"]["total"] == 5


# ------------------------------------------------------------------ drill-down


def tickets(user, officer, **params):
    return client_for(user).get(
        reverse("team-workload-officer-tickets", args=[officer.pk]), params
    )


def test_an_officers_open_tickets_are_listed(world):
    inc = incident(world, world.officer)
    req = request_(world, world.officer)
    finish(incident(world, world.officer), 1)

    response = tickets(world.admin, world.officer)

    assert response.status_code == 200
    assert response.data["officer"]["name"] == "Olivia Officer"
    assert response.data["state"] == "open"
    assert response.data["counts"] == {"incidents": 1, "service_requests": 1, "total": 2}
    kinds = {row["kind"]: row for row in response.data["results"]}
    assert set(kinds) == {"incident", "service"}
    assert kinds["incident"]["ticket_number"] == inc.ticket_number
    assert kinds["service"]["ticket_number"] == req.ticketNumber
    assert kinds["incident"]["priority"] == "P3"
    assert kinds["service"]["priority"] is None
    assert kinds["incident"]["accepted"] is False
    assert kinds["incident"]["campus"] == "TW Kibuli"


def test_the_tickets_can_be_narrowed_to_one_kind(world):
    incident(world, world.officer)
    request_(world, world.officer)

    only_incidents = tickets(world.admin, world.officer, kind="incident")
    only_requests = tickets(world.admin, world.officer, kind="service")

    assert [row["kind"] for row in only_incidents.data["results"]] == ["incident"]
    assert [row["kind"] for row in only_requests.data["results"]] == ["service"]


def test_completed_tickets_are_listed_newest_first_within_the_period(world):
    older = incident(world, world.officer)
    finish(older, 10)
    newer = incident(world, world.officer)
    finish(newer, 2)
    finish(incident(world, world.officer), 50)

    response = tickets(world.admin, world.officer, state="completed", period="30")

    assert [row["ticket_number"] for row in response.data["results"]] == [
        newer.ticket_number,
        older.ticket_number,
    ]
    assert response.data["counts"]["total"] == 2


def test_an_overdue_ticket_is_flagged_in_the_list(world):
    late = incident(world, world.officer)
    overdue(late)
    incident(world, world.officer)

    rows = {r["ticket_number"]: r for r in tickets(world.admin, world.officer).data["results"]}

    assert rows[late.ticket_number]["overdue"] is True
    assert sum(1 for r in rows.values() if r["overdue"]) == 1


def test_a_head_may_open_an_officer_of_their_department(world):
    incident(world, world.officer)

    assert tickets(world.head, world.officer).status_code == 200


def test_a_head_cannot_open_an_officer_of_another_department(world):
    facilities = make_user("Campus Action Officer", world.campus_a, world.facilities)
    incident(world, facilities, department=world.facilities)

    assert tickets(world.head, facilities).status_code == 404
    assert tickets(world.admin, facilities).status_code == 200


def test_only_officers_can_be_opened(world):
    assert tickets(world.admin, world.head).status_code == 404


def test_the_list_is_refused_to_everyone_else(world):
    supervisor = make_user("Department Supervisor", world.campus_a, world.ict)

    assert tickets(supervisor, world.officer).status_code == 403
    assert tickets(world.officer, world.officer).status_code == 403
    assert client_for().get(
        reverse("team-workload-officer-tickets", args=[world.officer.pk])
    ).status_code in (401, 403)


def test_a_bad_state_or_kind_is_refused(world):
    assert tickets(world.admin, world.officer, state="lost").status_code == 400
    assert tickets(world.admin, world.officer, kind="rumour").status_code == 400
    assert tickets(world.admin, world.officer, period="forever").status_code == 400


def test_a_very_long_list_is_cut_and_says_so(world, monkeypatch):
    monkeypatch.setattr(team_workload, "MAX_TICKETS_PER_KIND", 2)
    for _ in range(3):
        incident(world, world.officer)

    response = tickets(world.admin, world.officer)

    assert len(response.data["results"]) == 2
    assert response.data["counts"]["incidents"] == 3
    assert response.data["truncated"] is True
