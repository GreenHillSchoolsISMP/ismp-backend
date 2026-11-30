"""The tickets behind each Team workload summary card.

Clicking a card on the page lists the tickets that make up its number, across
every officer the page is showing. The same helpers and world as
``test_team_workload`` are used.
"""

import pytest
from django.urls import reverse

from ismp import team_workload
from ismp.models import ResolverAvailability
from ismp.tests.test_team_workload import (  # noqa: F401  (world is a fixture)
    backdate,
    client_for,
    finish,
    incident,
    make_user,
    overdue,
    request_,
    world,
)

pytestmark = pytest.mark.django_db


def listed(user, metric, **params):
    return client_for(user).get(reverse("team-workload-tickets"), {"metric": metric, **params})


def numbers(response):
    return [row["ticket_number"] for row in response.data["results"]]


def number_of(ticket):
    return getattr(ticket, "ticket_number", None) or ticket.ticketNumber


# ------------------------------------------------------------------ access


def test_an_administrator_and_a_head_may_open_it(world):
    assert listed(world.admin, "open").status_code == 200
    assert listed(world.head, "open").status_code == 200


@pytest.mark.parametrize(
    "role", ["Campus Action Officer", "Department Supervisor", "Staff", "Teacher"]
)
def test_everyone_else_is_refused(world, role):
    assert listed(make_user(role, world.campus_a, world.ict), "open").status_code == 403


def test_a_signed_out_visitor_is_refused(world):
    response = client_for().get(reverse("team-workload-tickets"), {"metric": "open"})

    assert response.status_code in (401, 403)


def test_an_unknown_metric_kind_or_period_is_refused(world):
    assert listed(world.admin, "gossip").status_code == 400
    assert client_for(world.admin).get(reverse("team-workload-tickets")).status_code == 400
    assert listed(world.admin, "open", kind="rumour").status_code == 400
    assert listed(world.admin, "completed", period="forever").status_code == 400
    assert listed(world.admin, "open", campus="north").status_code == 400


# ------------------------------------------------------------ the metrics


def test_open_lists_the_open_tickets_of_every_officer(world):
    other = make_user("Campus Action Officer", world.campus_b, world.ict, name="Eve Entebbe")
    mine = incident(world, world.officer)
    theirs = request_(world, other)
    finish(incident(world, world.officer), 1)
    gone = incident(world, world.officer)
    type(gone).objects.filter(pk=gone.pk).update(deleted_at=gone.created_at)
    incident(world, None)  # nobody's, so not on a desk

    response = listed(world.admin, "open")

    assert set(numbers(response)) == {number_of(mine), number_of(theirs)}
    assert response.data["counts"] == {"incidents": 1, "service_requests": 1, "total": 2}
    by_number = {row["ticket_number"]: row for row in response.data["results"]}
    assert by_number[number_of(mine)]["officer"] == {"id": world.officer.pk, "name": "Olivia Officer"}
    assert by_number[number_of(theirs)]["officer"]["name"] == "Eve Entebbe"
    assert by_number[number_of(theirs)]["kind"] == "service"


def test_the_longest_waiting_come_first(world):
    newest = incident(world, world.officer)
    oldest = request_(world, world.officer)
    middle = incident(world, world.officer)
    backdate(oldest, 9)
    backdate(middle, 5)
    backdate(newest, 1)

    assert numbers(listed(world.admin, "open")) == [
        number_of(oldest),
        number_of(middle),
        number_of(newest),
    ]


def test_awaiting_lists_only_what_has_not_been_accepted(world):
    waiting = incident(world, world.officer)
    incident(world, world.officer, accepted_at=waiting.created_at)
    also_waiting = request_(world, world.officer)

    response = listed(world.admin, "awaiting")

    assert set(numbers(response)) == {number_of(waiting), number_of(also_waiting)}


def test_overdue_lists_only_running_clocks_past_their_deadline(world):
    late_incident = incident(world, world.officer)
    late_request = request_(world, world.officer)
    overdue(late_incident)
    overdue(late_request)
    incident(world, world.officer)  # no clock
    finished = incident(world, world.officer)
    overdue(finished)
    finish(finished)

    response = listed(world.admin, "overdue")

    assert set(numbers(response)) == {number_of(late_incident), number_of(late_request)}
    assert all(row["overdue"] for row in response.data["results"])


def test_completed_follows_the_period_and_lists_the_latest_first(world):
    old = incident(world, world.officer)
    finish(old, 20)
    recent = request_(world, world.officer)
    finish(recent, 2, status="CLOSED")
    finish(incident(world, world.officer), 80)

    month = listed(world.admin, "completed", period="30")
    everything = listed(world.admin, "completed", period="all")

    assert numbers(month) == [number_of(recent), number_of(old)]
    assert month.data["counts"]["total"] == 2
    assert everything.data["counts"]["total"] == 3
    assert listed(world.admin, "completed", period="7").data["counts"]["total"] == 1


def test_unassigned_lists_open_tickets_that_belong_to_no_officer(world):
    waiting = incident(world, None)
    request_waiting = request_(world, None)
    finish(incident(world, None), 1)
    incident(world, world.officer)

    response = listed(world.admin, "unassigned")

    assert set(numbers(response)) == {number_of(waiting), number_of(request_waiting)}
    assert all(row["officer"] is None for row in response.data["results"])
    assert response.data["counts"] == {"incidents": 1, "service_requests": 1, "total": 2}


def test_a_kind_can_be_asked_for_alone(world):
    incident(world, world.officer)
    request_(world, world.officer)

    only_incidents = listed(world.admin, "open", kind="incident")
    only_requests = listed(world.admin, "open", kind="service")

    assert [row["kind"] for row in only_incidents.data["results"]] == ["incident"]
    assert [row["kind"] for row in only_requests.data["results"]] == ["service"]
    assert only_incidents.data["counts"] == {"incidents": 1, "service_requests": 0, "total": 1}


# ---------------------------------------------------------- scope and filters


def test_a_head_is_shown_only_their_own_departments_tickets(world):
    facilities = make_user("Campus Action Officer", world.campus_a, world.facilities)
    mine = incident(world, world.officer)
    incident(world, facilities, department=world.facilities)
    my_unassigned = incident(world, None)
    incident(world, None, department=world.facilities)

    assert numbers(listed(world.head, "open")) == [number_of(mine)]
    assert numbers(listed(world.head, "unassigned")) == [number_of(my_unassigned)]
    assert listed(world.admin, "open").data["counts"]["total"] == 2
    assert listed(world.admin, "unassigned").data["counts"]["total"] == 2


def test_a_head_cannot_widen_the_list_with_a_filter(world):
    facilities = make_user("Campus Action Officer", world.campus_a, world.facilities)
    incident(world, facilities, department=world.facilities)

    response = listed(world.head, "open", department=world.facilities.pk)

    assert response.status_code == 200
    assert numbers(response) == []


def test_the_officer_filters_narrow_the_lists(world):
    away = make_user("Campus Action Officer", world.campus_b, world.facilities, name="Una Away")
    ResolverAvailability.objects.create(user=away, is_available=False)
    mine = incident(world, world.officer)
    theirs = incident(world, away, department=world.facilities, campus=world.campus_b)

    assert numbers(listed(world.admin, "open", campus=world.campus_b.pk)) == [number_of(theirs)]
    assert numbers(listed(world.admin, "open", department=world.ict.pk)) == [number_of(mine)]
    assert numbers(listed(world.admin, "open", available="false")) == [number_of(theirs)]
    assert numbers(listed(world.admin, "open", search="oliv")) == [number_of(mine)]


def test_the_filters_about_officers_do_not_hide_unassigned_tickets(world):
    waiting = incident(world, None)

    # No officer is called this, yet the ticket nobody has is still listed.
    response = listed(world.admin, "unassigned", search="nobody-called-this", available="false")

    assert numbers(response) == [number_of(waiting)]


def test_unassigned_follows_the_campus_and_department_filters(world):
    here = incident(world, None)
    incident(world, None, campus=world.campus_b)
    incident(world, None, department=world.facilities)

    assert numbers(listed(world.admin, "unassigned", campus=world.campus_a.pk, department=world.ict.pk)) == [
        number_of(here)
    ]


# ------------------------------------------------------------- consistency


@pytest.mark.parametrize(
    "metric, summary_key",
    [
        ("open", "open"),
        ("awaiting", "awaiting_acceptance"),
        ("overdue", "overdue"),
        ("unassigned", "unassigned"),
        ("completed", "completed"),
    ],
)
def test_each_card_number_matches_the_tickets_listed_for_it(world, metric, summary_key):
    """The number on a card and the list behind it can never disagree."""
    other = make_user("Campus Action Officer", world.campus_b, world.ict, name="Eve Entebbe")
    for officer in (world.officer, other):
        incident(world, officer)
        request_(world, officer, accepted_at=None)
        overdue(incident(world, officer))
        overdue(request_(world, officer))
        finish(incident(world, officer), 3)
        finish(request_(world, officer), 10, status="CLOSED")
    incident(world, None)
    request_(world, None)

    summary = listed_summary(world.admin)[summary_key]
    behind = listed(world.admin, metric).data["counts"]

    assert behind == summary


def listed_summary(user):
    return client_for(user).get(reverse("team-workload")).data["summary"]


def test_a_head_sees_the_same_numbers_in_the_card_and_the_list(world):
    facilities = make_user("Campus Action Officer", world.campus_a, world.facilities)
    incident(world, world.officer)
    overdue(request_(world, world.officer))
    incident(world, facilities, department=world.facilities)
    incident(world, None)
    incident(world, None, department=world.facilities)

    summary = listed_summary(world.head)

    for metric, key in (("open", "open"), ("overdue", "overdue"), ("unassigned", "unassigned")):
        assert listed(world.head, metric).data["counts"] == summary[key]


def test_a_very_long_list_is_cut_and_says_so(world, monkeypatch):
    monkeypatch.setattr(team_workload, "MAX_TICKETS_PER_KIND", 2)
    for _ in range(3):
        incident(world, world.officer)

    response = listed(world.admin, "open")

    assert len(response.data["results"]) == 2
    assert response.data["counts"]["incidents"] == 3
    assert response.data["truncated"] is True
