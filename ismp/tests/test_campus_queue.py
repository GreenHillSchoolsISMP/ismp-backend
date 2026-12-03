"""Tests for the campus department queue (CA-01).

The factories at the top create their own campuses, departments and
categories with "QT" names so they cannot collide with seeded data. If your
Campus, Department, Category or Subcategory models need extra required
fields, adjust the make_* helpers; nothing below depends on them.
"""

import itertools
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentSlaEscalation,
    Service,
    ServiceRequest,
    Subcategory,
    SuggestedResolver,
    UserProfile,
)

pytestmark = pytest.mark.django_db

_counter = itertools.count(1)
_DEFAULT = object()


# Factories 


def make_department(name):
    return Department.objects.create(name=name)


def make_campus(name):
    return Campus.objects.create(name=name)


def make_user(role, campus=None, department=None, with_profile=True):
    n = next(_counter)
    user = get_user_model().objects.create(username=f"qt-user-{n}")
    if with_profile:
        UserProfile.objects.update_or_create(
            user=user,
            defaults={"role": role, "campus": campus, "department": department},
        )
    return user


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user=user)
    return client


def make_incident(world, campus=_DEFAULT, department=_DEFAULT, **overrides):
    campus = world.campus_a if campus is _DEFAULT else campus
    department = world.ict if department is _DEFAULT else department
    category, subcategory = world.catalogue[(department or world.ict).pk]
    n = next(_counter)
    fields = {
        "campus": campus,
        "department": department,
        "category": category,
        "subcategory": subcategory,
        "title": f"Incident {n}",
        "location": "Room 1",
        "description": "Something broke",
        "priority": "P3",
        "sla": "24 hours",
        "ticket_number": f"QT-INC-{n}",
        "status": "OPEN",
    }
    fields.update(overrides)
    return Incident.objects.create(**fields)


def make_service(world, campus=_DEFAULT, department=_DEFAULT, **overrides):
    campus = world.campus_a if campus is _DEFAULT else campus
    department = world.ict if department is _DEFAULT else department
    n = next(_counter)
    fields = {
        "ticket_type": "SERVICE",
        "campus": campus,
        "department": department,
        "service": world.services[(department or world.ict).pk],
        "category": "Software request",
        "title": f"Request {n}",
        "description": "Please install",
        "reportedBy": "Requester",
        "status": "SUBMITTED",
    }
    fields.update(overrides)
    return ServiceRequest.objects.create(**fields)


def backdate(ticket, days):
    """created_at / createdAt are auto_now_add, so set them with update()."""
    stamp = timezone.now() - timedelta(days=days)
    field = "createdAt" if isinstance(ticket, ServiceRequest) else "created_at"
    type(ticket).objects.filter(pk=ticket.pk).update(**{field: stamp})
    return ticket


def number_of(ticket):
    return (
        ticket.ticketNumber if isinstance(ticket, ServiceRequest) else ticket.ticket_number
    )


def get_queue(client, **params):
    return client.get(reverse("campus-queue"), params)


def numbers(response):
    return [item["ticket_number"] for item in response.data["results"]]


@pytest.fixture
def world():
    ict = make_department("QT ICT")
    facilities = make_department("QT Facilities")

    catalogue = {}
    services = {}
    for department in (ict, facilities):
        category = Category.objects.create(
            department=department, name=f"QT {department.name} category"
        )
        subcategory = Subcategory.objects.create(
            category=category,
            name=f"QT {department.name} subcategory",
            priority="P3",
        )
        catalogue[department.pk] = (category, subcategory)
        services[department.pk] = Service.objects.create(
            department=department, name=f"QT {department.name} service"
        )

    campus_a = make_campus("QT Kibuli")
    campus_b = make_campus("QT Entebbe")

    return SimpleNamespace(
        ict=ict,
        facilities=facilities,
        campus_a=campus_a,
        campus_b=campus_b,
        catalogue=catalogue,
        services=services,
        officer=make_user("Campus Action Officer", campus_a, ict),
    )


@pytest.fixture
def officer_client(world):
    return client_for(world.officer)


# Access
def test_unauthenticated_user_cannot_open_the_queue(world):
    response = get_queue(client_for())

    assert response.status_code in (401, 403)


@pytest.mark.parametrize("role", ["Staff", "Teacher", "Student", "Parent"])
def test_roles_without_queue_access_are_refused(world, role):
    user = make_user(role, world.campus_a, world.ict)

    response = get_queue(client_for(user))

    assert response.status_code == 403


def test_user_without_a_profile_is_refused(world):
    user = make_user("Staff", with_profile=False)

    response = get_queue(client_for(user))

    assert response.status_code == 403


@pytest.mark.parametrize(
    "role", ["Campus Action Officer", "Department Supervisor"]
)
def test_scoped_role_with_missing_campus_or_department_is_refused(world, role):
    no_campus = make_user(role, None, world.ict)
    no_department = make_user(role, world.campus_a, None)
    make_incident(world)

    assert get_queue(client_for(no_campus)).status_code == 403
    assert get_queue(client_for(no_department)).status_code == 403


def test_department_head_without_a_department_is_refused(world):
    user = make_user("Department Head", world.campus_a, None)

    response = get_queue(client_for(user))

    assert response.status_code == 403


# Scoping 
def test_officer_sees_own_campus_and_department_only(world, officer_client):
    mine_incident = make_incident(world)
    mine_service = make_service(world)
    make_incident(world, campus=world.campus_b)
    make_service(world, campus=world.campus_b)
    make_incident(world, department=world.facilities)
    make_service(world, department=world.facilities)

    response = get_queue(officer_client)

    assert response.status_code == 200
    assert set(numbers(response)) == {
        number_of(mine_incident),
        number_of(mine_service),
    }
    assert response.data["count"] == 2


def test_supervisor_has_the_same_scope_as_an_officer(world):
    supervisor = make_user("Department Supervisor", world.campus_a, world.ict)
    mine = make_incident(world)
    make_incident(world, campus=world.campus_b)

    response = get_queue(client_for(supervisor))

    assert numbers(response) == [number_of(mine)]


def test_query_parameters_cannot_widen_the_scope(world, officer_client):
    mine = make_incident(world)
    other_campus = make_incident(world, campus=world.campus_b)
    other_department = make_incident(world, department=world.facilities)

    response = get_queue(
        officer_client,
        campus=world.campus_b.pk,
        campus_id=world.campus_b.pk,
        department=world.facilities.pk,
        department_id=world.facilities.pk,
    )

    assert numbers(response) == [number_of(mine)]
    assert number_of(other_campus) not in numbers(response)
    assert number_of(other_department) not in numbers(response)


def test_department_head_sees_own_department_across_campuses(world):
    head = make_user("Department Head", world.campus_a, world.ict)
    in_a = make_incident(world)
    in_b = make_incident(world, campus=world.campus_b)
    service_b = make_service(world, campus=world.campus_b)
    make_incident(world, department=world.facilities)

    response = get_queue(client_for(head))

    assert set(numbers(response)) == {
        number_of(in_a),
        number_of(in_b),
        number_of(service_b),
    }


def test_administrator_sees_every_campus_and_department(world):
    admin = make_user("Administrator")
    created = [
        make_incident(world),
        make_incident(world, campus=world.campus_b),
        make_incident(world, department=world.facilities),
        make_service(world, campus=world.campus_b),
    ]

    response = get_queue(client_for(admin))

    assert {number_of(t) for t in created} <= set(numbers(response))
    assert response.data["scope"] == {
        "role": "Administrator",
        "campus": None,
        "department": None,
    }


def test_scope_summary_names_the_officers_campus_and_department(
    world, officer_client
):
    response = get_queue(officer_client)

    assert response.data["scope"] == {
        "role": "Campus Action Officer",
        "campus": "QT Kibuli",
        "department": "QT ICT",
    }


def test_deleted_tickets_are_left_out(world, officer_client):
    visible = make_incident(world)
    make_incident(world, deleted_at=timezone.now())
    make_service(world, deleted_at=timezone.now())

    response = get_queue(officer_client)

    assert numbers(response) == [number_of(visible)]


def test_legacy_incident_type_tickets_are_not_duplicated(world, officer_client):
    make_service(world, ticket_type="INCIDENT")
    service = make_service(world)

    response = get_queue(officer_client)

    assert numbers(response) == [number_of(service)]


def test_service_request_without_a_campus_is_not_in_a_campus_queue(
    world, officer_client
):
    make_service(world, campus=None)

    response = get_queue(officer_client)

    assert response.data["count"] == 0


# Response shape
def test_incident_and_service_results_share_one_shape(world, officer_client):
    incident = make_incident(world, priority="P2", sla="4-8 hours")
    service = make_service(world)

    response = get_queue(officer_client)
    by_number = {item["ticket_number"]: item for item in response.data["results"]}

    expected_keys = {
        "ticket_number",
        "kind",
        "title",
        "status",
        "state",
        "state_label",
        "priority",
        "sla",
        "required_by",
        "category",
        "subcategory",
        "location",
        "campus_id",
        "campus",
        "department_id",
        "department",
        "reported_by",
        "assigned_to_id",
        "assigned_to_name",
        "accepted_at",
        "auto_assigned",
        "awaiting_confirmation",
        "routing_reason",
        "picked_up",
        "suggested_for_me",
        "suggested_for",
        "created_at",
        "age_days",
        "sla_due_at",
        "sla_target_minutes",
        "sla_remaining_minutes",
        "sla_percent_elapsed",
        "sla_clock",
        "sla_paused",
        "closure_deadline_at",
        "closure_reminder_sent_at",
        "closed",
        "closed_at",
        "was_reopened",
        "current_escalation_tier",
        "escalation_history",
        "details",
        "lifecycle",
        "approved_at",
        "provided_at",
        "declined_at",
        "decline_reason",
        "allocation",
        "fulfilment_kind",
        "offer",
        "scheduled_start",
        "scheduled_end",
    }
    incident_item = by_number[number_of(incident)]
    service_item = by_number[number_of(service)]
    assert set(incident_item) == expected_keys
    assert set(service_item) == expected_keys
    assert incident_item["kind"] == "incident"
    assert incident_item["priority"] == "P2"
    assert incident_item["sla"] == "4-8 hours"
    assert service_item["kind"] == "service"
    assert service_item["priority"] is None
    assert service_item["sla"] is None
    assert service_item["campus"] == "QT Kibuli"
    assert service_item["department"] == "QT ICT"


def test_age_days_is_reported(world, officer_client):
    backdate(make_incident(world), days=5)

    response = get_queue(officer_client)

    assert response.data["results"][0]["age_days"] == 5


# Status filter
def test_status_filter_matches_both_ticket_kinds(world, officer_client):
    open_incident = make_incident(world, status="OPEN")
    open_service = make_service(world, status="OPEN")
    make_incident(world, status="IN_PROGRESS")
    make_service(world, status="SUBMITTED")

    response = get_queue(officer_client, status="OPEN")

    assert set(numbers(response)) == {
        number_of(open_incident),
        number_of(open_service),
    }


def test_status_filter_accepts_several_values_in_any_case(world, officer_client):
    open_incident = make_incident(world, status="OPEN")
    progress_service = make_service(world, status="IN_PROGRESS")
    make_incident(world, status="RESOLVED")

    response = get_queue(officer_client, status="open,in_progress")

    assert set(numbers(response)) == {
        number_of(open_incident),
        number_of(progress_service),
    }


def test_status_only_valid_for_one_kind_excludes_the_other(world, officer_client):
    closed_incident = make_incident(world, status="CLOSED")
    make_service(world, status="RESOLVED")
    submitted_service = make_service(world, status="SUBMITTED")

    assert numbers(get_queue(officer_client, status="CLOSED")) == [
        number_of(closed_incident)
    ]
    assert numbers(get_queue(officer_client, status="SUBMITTED")) == [
        number_of(submitted_service)
    ]


def test_unknown_status_is_rejected(world, officer_client):
    response = get_queue(officer_client, status="DONE")

    assert response.status_code == 400
    assert "status" in response.data


def test_empty_status_means_no_filter(world, officer_client):
    make_incident(world)

    response = get_queue(officer_client, status="")

    assert response.status_code == 200
    assert response.data["count"] == 1


# Priority filter
def test_priority_filter_returns_matching_incidents_only(world, officer_client):
    p1 = make_incident(world, priority="P1")
    make_incident(world, priority="P3")
    make_service(world)

    response = get_queue(officer_client, priority="P1")

    assert numbers(response) == [number_of(p1)]


def test_priority_filter_accepts_several_values_in_any_case(world, officer_client):
    p1 = make_incident(world, priority="P1")
    p2 = make_incident(world, priority="P2")
    make_incident(world, priority="P4")

    response = get_queue(officer_client, priority="p1,P2")

    assert set(numbers(response)) == {number_of(p1), number_of(p2)}


def test_unknown_priority_is_rejected(world, officer_client):
    response = get_queue(officer_client, priority="URGENT")

    assert response.status_code == 400
    assert "priority" in response.data


# Age filter 
def test_older_than_days_separates_old_and_new_tickets(world, officer_client):
    old_incident = backdate(make_incident(world), days=5)
    old_service = backdate(make_service(world), days=10)
    make_incident(world)
    backdate(make_service(world), days=1)

    response = get_queue(officer_client, older_than_days=3)

    assert set(numbers(response)) == {
        number_of(old_incident),
        number_of(old_service),
    }


@pytest.mark.parametrize("value", ["abc", "-1", "2.5", "99999"])
def test_invalid_older_than_days_is_rejected(world, officer_client, value):
    response = get_queue(officer_client, older_than_days=value)

    assert response.status_code == 400
    assert "older_than_days" in response.data


# Sorting
def test_default_order_is_oldest_first(world, officer_client):
    newest = make_incident(world)
    oldest = backdate(make_service(world), days=9)
    middle = backdate(make_incident(world), days=4)

    response = get_queue(officer_client)

    assert numbers(response) == [
        number_of(oldest),
        number_of(middle),
        number_of(newest),
    ]


def test_ordering_by_created_at_descending(world, officer_client):
    newest = make_incident(world)
    oldest = backdate(make_incident(world), days=9)

    response = get_queue(officer_client, ordering="-created_at")

    assert numbers(response) == [number_of(newest), number_of(oldest)]


def test_ordering_by_priority_lists_service_requests_last(world, officer_client):
    p3 = make_incident(world, priority="P3")
    p1 = make_incident(world, priority="P1")
    p2 = make_incident(world, priority="P2")
    service = make_service(world)

    ascending = get_queue(officer_client, ordering="priority")
    descending = get_queue(officer_client, ordering="-priority")

    assert numbers(ascending) == [
        number_of(p1),
        number_of(p2),
        number_of(p3),
        number_of(service),
    ]
    assert numbers(descending) == [
        number_of(p3),
        number_of(p2),
        number_of(p1),
        number_of(service),
    ]


def test_equal_priorities_fall_back_to_oldest_first(world, officer_client):
    newer = make_incident(world, priority="P2")
    older = backdate(make_incident(world, priority="P2"), days=3)

    response = get_queue(officer_client, ordering="priority")

    assert numbers(response) == [number_of(older), number_of(newer)]


def test_ordering_by_status_follows_the_workflow(world, officer_client):
    in_progress = make_incident(world, status="IN_PROGRESS")
    submitted = make_service(world, status="SUBMITTED")
    opened = make_incident(world, status="OPEN")

    response = get_queue(officer_client, ordering="status")

    assert numbers(response) == [
        number_of(submitted),
        number_of(opened),
        number_of(in_progress),
    ]


def test_ordering_by_required_by_lists_missing_dates_last(world, officer_client):
    soon = timezone.now() + timedelta(days=1)
    later = timezone.now() + timedelta(days=7)
    service_later = make_service(world, required_by=later)
    incident_soon = make_incident(world, required_by=soon)
    incident_none = make_incident(world)

    ascending = get_queue(officer_client, ordering="required_by")
    descending = get_queue(officer_client, ordering="-required_by")

    assert numbers(ascending) == [
        number_of(incident_soon),
        number_of(service_later),
        number_of(incident_none),
    ]
    assert numbers(descending) == [
        number_of(service_later),
        number_of(incident_soon),
        number_of(incident_none),
    ]


def test_unknown_ordering_is_rejected(world, officer_client):
    response = get_queue(officer_client, ordering="title")

    assert response.status_code == 400
    assert "ordering" in response.data


# Combined 
def test_filters_and_ordering_work_together(world, officer_client):
    match_old = backdate(make_incident(world, priority="P1", status="OPEN"), 8)
    match_older = backdate(make_incident(world, priority="P1", status="OPEN"), 12)
    backdate(make_incident(world, priority="P1", status="OPEN"), 1)
    backdate(make_incident(world, priority="P2", status="OPEN"), 9)
    backdate(make_incident(world, priority="P1", status="RESOLVED"), 9)
    backdate(make_incident(world, priority="P1", status="OPEN", campus=world.campus_b), 9)

    response = get_queue(
        officer_client,
        status="OPEN",
        priority="P1",
        older_than_days=3,
        ordering="-created_at",
    )

    assert numbers(response) == [number_of(match_old), number_of(match_older)]


def test_empty_queue_returns_an_empty_list(world, officer_client):
    response = get_queue(officer_client)

    assert response.status_code == 200
    assert response.data["count"] == 0
    assert response.data["results"] == []

# Ownership
def test_unassigned_ticket_has_empty_ownership_fields(world, officer_client):
    make_incident(world)
    make_service(world)

    response = get_queue(officer_client)

    assert response.data["count"] == 2
    for item in response.data["results"]:
        assert item["assigned_to_id"] is None
        assert item["assigned_to_name"] == ""
        assert item["accepted_at"] is None


def test_assigned_ticket_shows_the_assignee_and_acceptance(world, officer_client):
    colleague = make_user("Campus Action Officer", world.campus_a, world.ict)
    UserProfile.objects.filter(user=colleague).update(full_name="Grace Akello")
    accepted = timezone.now()
    incident = make_incident(world, assigned_to=colleague, accepted_at=accepted)
    service = make_service(world, assigned_to=colleague)

    response = get_queue(officer_client)
    by_number = {item["ticket_number"]: item for item in response.data["results"]}

    incident_item = by_number[number_of(incident)]
    assert incident_item["assigned_to_id"] == colleague.pk
    assert incident_item["assigned_to_name"] == "Grace Akello"
    assert incident_item["accepted_at"] == accepted
    service_item = by_number[number_of(service)]
    assert service_item["assigned_to_id"] == colleague.pk
    assert service_item["accepted_at"] is None


def test_assignee_name_falls_back_to_the_username(world, officer_client):
    no_profile = make_user("Staff", with_profile=False)
    blank_name = make_user("Campus Action Officer", world.campus_a, world.ict)
    incident = make_incident(world, assigned_to=no_profile)
    service = make_service(world, assigned_to=blank_name)

    response = get_queue(officer_client)
    by_number = {item["ticket_number"]: item for item in response.data["results"]}

    assert by_number[number_of(incident)]["assigned_to_name"] == no_profile.username
    assert by_number[number_of(service)]["assigned_to_name"] == blank_name.username


# Assigned filter
def test_assigned_me_returns_only_my_tickets(world, officer_client):
    colleague = make_user("Campus Action Officer", world.campus_a, world.ict)
    mine_incident = make_incident(world, assigned_to=world.officer)
    mine_service = make_service(world, assigned_to=world.officer)
    make_incident(world, assigned_to=colleague)
    make_service(world)
    make_incident(world)

    response = get_queue(officer_client, assigned="me")

    assert set(numbers(response)) == {
        number_of(mine_incident),
        number_of(mine_service),
    }


def test_assigned_unassigned_returns_only_unclaimed_tickets(world, officer_client):
    colleague = make_user("Campus Action Officer", world.campus_a, world.ict)
    unclaimed_incident = make_incident(world)
    unclaimed_service = make_service(world)
    make_incident(world, assigned_to=world.officer)
    make_service(world, assigned_to=colleague)

    response = get_queue(officer_client, assigned="unassigned")

    assert set(numbers(response)) == {
        number_of(unclaimed_incident),
        number_of(unclaimed_service),
    }


def test_assigned_filter_ignores_case_and_empty_means_no_filter(
    world, officer_client
):
    mine = make_incident(world, assigned_to=world.officer)
    other = make_incident(world)

    assert numbers(get_queue(officer_client, assigned="ME")) == [number_of(mine)]
    assert set(numbers(get_queue(officer_client, assigned=""))) == {
        number_of(mine),
        number_of(other),
    }


def test_unknown_assigned_value_is_rejected(world, officer_client):
    response = get_queue(officer_client, assigned="everyone")

    assert response.status_code == 400
    assert "assigned" in response.data


def test_assigned_me_cannot_widen_the_scope(world, officer_client):
    mine = make_incident(world, assigned_to=world.officer)
    make_incident(world, campus=world.campus_b, assigned_to=world.officer)

    response = get_queue(officer_client, assigned="me")

    assert numbers(response) == [number_of(mine)]


def test_assigned_me_combines_with_other_filters(world, officer_client):
    open_mine = make_incident(world, assigned_to=world.officer, status="OPEN")
    make_incident(world, assigned_to=world.officer, status="RESOLVED")
    make_incident(world, status="OPEN")

    response = get_queue(officer_client, assigned="me", status="OPEN")

    assert numbers(response) == [number_of(open_mine)]

def test_queue_items_include_display_state(world, officer_client):
    from ismp.models import Incident, ServiceRequest

    incident = make_incident(world)
    service = make_service(world)
    Incident.objects.filter(pk=incident.pk).update(status="PENDING_PARTS")
    ServiceRequest.objects.filter(pk=service.pk).update(status="RESOLVED")

    response = get_queue(officer_client)
    by_number = {item["ticket_number"]: item for item in response.data["results"]}

    incident_item = by_number[number_of(incident)]
    service_item = by_number[number_of(service)]

    assert incident_item["status"] == "PENDING_PARTS"
    assert incident_item["state"] == "IN_PROGRESS"
    assert incident_item["state_label"] == "In Progress"
    assert service_item["status"] == "RESOLVED"
    assert service_item["state"] == "RESOLVED"
    assert service_item["state_label"] == "Resolved"


def test_queue_exposes_authoritative_incident_escalation_history(
    world, officer_client
):
    incident = make_incident(world)
    IncidentSlaEscalation.objects.create(
        incident=incident,
        episode=1,
        event_type=IncidentSlaEscalation.EVENT_BREACHED,
        tier=1,
    )
    IncidentSlaEscalation.objects.create(
        incident=incident,
        episode=1,
        event_type=IncidentSlaEscalation.EVENT_TIER2_OVERDUE,
        tier=2,
    )

    response = get_queue(officer_client)
    item = next(
        row
        for row in response.data["results"]
        if row["ticket_number"] == number_of(incident)
    )

    assert item["current_escalation_tier"] == 2
    assert [row["event_type"] for row in item["escalation_history"]] == [
        "BREACHED",
        "TIER2_OVERDUE",
    ]
    assert item["escalation_history"][1]["reason"] == "Tier 2 overdue"


def test_state_filter_groups_waiting_statuses_under_in_progress(
    world, officer_client
):
    in_progress = make_incident(world, status="IN_PROGRESS")
    pending = make_incident(world, status="PENDING")
    pending_parts = make_incident(world, status="PENDING_PARTS")
    service_in_progress = make_service(world, status="IN_PROGRESS")
    make_incident(world, status="OPEN")
    make_incident(world, status="RESOLVED")

    response = get_queue(officer_client, state="in_progress")

    assert response.status_code == 200
    assert set(numbers(response)) == {
        number_of(in_progress),
        number_of(pending),
        number_of(pending_parts),
        number_of(service_in_progress),
    }


def test_state_filter_open_includes_submitted_requests(world, officer_client):
    open_incident = make_incident(world, status="OPEN")
    submitted = make_service(world, status="SUBMITTED")
    make_incident(world, status="IN_PROGRESS")

    response = get_queue(officer_client, state="open")

    assert set(numbers(response)) == {
        number_of(open_incident),
        number_of(submitted),
    }


def test_state_filter_closed_only_returns_incidents(world, officer_client):
    closed = make_incident(world, status="CLOSED")
    make_service(world, status="RESOLVED")
    make_incident(world, status="OPEN")

    response = get_queue(officer_client, state="closed")

    assert numbers(response) == [number_of(closed)]


def test_state_filter_accepts_several_states_and_hyphens(
    world, officer_client
):
    open_incident = make_incident(world, status="OPEN")
    resolved = make_incident(world, status="RESOLVED")
    make_incident(world, status="IN_PROGRESS")

    response = get_queue(officer_client, state="open,resolved")
    assert set(numbers(response)) == {
        number_of(open_incident),
        number_of(resolved),
    }

    in_progress = make_incident(world, status="IN_PROGRESS")
    response = get_queue(officer_client, state="in-progress")
    assert number_of(in_progress) in numbers(response)


def test_state_filter_combines_with_status_filter(world, officer_client):
    make_incident(world, status="IN_PROGRESS")
    pending_parts = make_incident(world, status="PENDING_PARTS")

    response = get_queue(
        officer_client, state="in_progress", status="pending_parts"
    )

    assert numbers(response) == [number_of(pending_parts)]


def test_state_filter_rejects_unknown_state(world, officer_client):
    response = get_queue(officer_client, state="finished")

    assert response.status_code == 400
    assert "state" in response.data

def get_summary(client, **params):
    return client.get(reverse("campus-queue-summary"), params)


def state_counts(response):
    return {item["state"]: item["count"] for item in response.data["states"]}


def test_summary_counts_incidents_and_service_requests_by_state(
    world, officer_client
):
    make_incident(world, status="OPEN")
    make_incident(world, status="OPEN")
    make_incident(world, status="PENDING_PARTS")
    make_incident(world, status="RESOLVED")
    make_incident(world, status="CLOSED")
    make_service(world, status="SUBMITTED")
    make_service(world, status="IN_PROGRESS")

    response = get_summary(officer_client)

    assert response.status_code == 200
    assert response.data["total"] == 7
    assert [item["state"] for item in response.data["states"]] == [
        "OPEN",
        "IN_PROGRESS",
        "RESOLVED",
        "CLOSED",
    ]
    assert state_counts(response) == {
        "OPEN": 3,
        "IN_PROGRESS": 2,
        "RESOLVED": 1,
        "CLOSED": 1,
    }


def test_summary_ignores_other_campuses_and_deleted_tickets(
    world, officer_client
):
 
    make_incident(world, status="OPEN")
    make_incident(world, campus=world.campus_b, status="OPEN")
    binned = make_incident(world, status="OPEN")
    Incident.objects.filter(pk=binned.pk).update(deleted_at=timezone.now())

    response = get_summary(officer_client)

    assert state_counts(response)["OPEN"] == 1
    assert response.data["total"] == 1


def test_summary_can_count_only_my_tickets(world, officer_client):
    make_incident(world, status="IN_PROGRESS", assigned_to=world.officer)
    make_incident(world, status="IN_PROGRESS")

    mine = get_summary(officer_client, assigned="me")
    unassigned = get_summary(officer_client, assigned="unassigned")

    assert state_counts(mine)["IN_PROGRESS"] == 1
    assert state_counts(unassigned)["IN_PROGRESS"] == 1


def test_summary_requires_queue_access():
    from rest_framework.test import APIClient

    response = APIClient().get(reverse("campus-queue-summary"))

    assert response.status_code in (401, 403)

def test_queue_shows_whether_a_ticket_was_auto_assigned(world, officer_client):
    resolver = make_user("Campus Action Officer", world.campus_a, world.ict)
    reason = (
        "Auto-assigned using the department responsibility for "
        "QT Kibuli, QT ICT (priority 1)."
    )
    tagged = make_incident(
        world,
        assigned_to=resolver,
        auto_assigned=True,
        routing_reason=reason,
    )
    plain = make_incident(world)

    response = get_queue(officer_client)
    by_number = {item["ticket_number"]: item for item in response.data["results"]}

    tagged_item = by_number[number_of(tagged)]
    assert tagged_item["auto_assigned"] is True
    assert tagged_item["routing_reason"] == reason
    assert tagged_item["assigned_to_id"] == resolver.pk

    plain_item = by_number[number_of(plain)]
    assert plain_item["auto_assigned"] is False
    assert plain_item["routing_reason"] == ""

def test_unassigned_filter_includes_tickets_that_are_only_tagged(
    world, officer_client
):
    resolver = make_user("Campus Action Officer", world.campus_a, world.ict)
    plain = make_incident(world)
    tagged = make_incident(world, assigned_to=resolver, auto_assigned=True)
    make_incident(
        world,
        assigned_to=resolver,
        auto_assigned=True,
        accepted_at=timezone.now(),
    )
    make_incident(
        world,
        assigned_to=resolver,
        accepted_at=timezone.now(),
    )

    result = numbers(get_queue(officer_client, assigned="unassigned"))

    assert set(result) == {number_of(plain), number_of(tagged)}

def test_queue_shows_who_a_waiting_ticket_is_suggested_for(
    world, officer_client
):
    colleague = make_user("Campus Action Officer", world.campus_a, world.ict)
    waiting = make_incident(world)
    untouched = make_incident(world)
    SuggestedResolver.objects.create(incident=waiting, resolver=world.officer)
    SuggestedResolver.objects.create(incident=waiting, resolver=colleague)

    response = get_queue(officer_client)
    by_number = {item["ticket_number"]: item for item in response.data["results"]}

    item = by_number[number_of(waiting)]
    assert item["suggested_for_me"] is True
    assert [entry["id"] for entry in item["suggested_for"]] == sorted(
        [world.officer.pk, colleague.pk]
    )
    assert all(entry["name"] for entry in item["suggested_for"])

    quiet = by_number[number_of(untouched)]
    assert quiet["suggested_for_me"] is False
    assert quiet["suggested_for"] == []


def test_a_ticket_suggested_for_a_colleague_is_not_suggested_for_me(
    world, officer_client
):
    colleague = make_user("Campus Action Officer", world.campus_a, world.ict)
    waiting = make_incident(world)
    SuggestedResolver.objects.create(incident=waiting, resolver=colleague)

    response = get_queue(officer_client)
    by_number = {item["ticket_number"]: item for item in response.data["results"]}

    item = by_number[number_of(waiting)]
    assert item["suggested_for_me"] is False
    assert [entry["id"] for entry in item["suggested_for"]] == [colleague.pk]


def test_suggested_filter_returns_only_tickets_suggested_for_me(
    world, officer_client
):
    colleague = make_user("Campus Action Officer", world.campus_a, world.ict)
    mine = make_incident(world)
    mine_service = make_service(world)
    theirs = make_incident(world)
    make_incident(world)
    SuggestedResolver.objects.create(incident=mine, resolver=world.officer)
    SuggestedResolver.objects.create(
        service_request=mine_service, resolver=world.officer
    )
    SuggestedResolver.objects.create(incident=theirs, resolver=colleague)

    result = numbers(get_queue(officer_client, suggested="me"))

    assert set(result) == {number_of(mine), number_of(mine_service)}


def test_suggested_filter_rejects_unknown_values(world, officer_client):
    response = get_queue(officer_client, suggested="everyone")

    assert response.status_code == 400
    assert "suggested" in response.data


def test_picked_up_means_assigned_and_accepted(world, officer_client):
    resolver = make_user("Campus Action Officer", world.campus_a, world.ict)
    picked = make_incident(
        world, assigned_to=resolver, accepted_at=timezone.now()
    )
    tagged = make_incident(world, assigned_to=resolver, auto_assigned=True)
    waiting = make_incident(world)
    service = make_service(
        world, assigned_to=resolver, accepted_at=timezone.now()
    )

    response = get_queue(officer_client)
    by_number = {item["ticket_number"]: item for item in response.data["results"]}

    assert by_number[number_of(picked)]["picked_up"] is True
    assert by_number[number_of(tagged)]["picked_up"] is False
    assert by_number[number_of(waiting)]["picked_up"] is False
    assert by_number[number_of(service)]["picked_up"] is True

def test_summary_counts_tickets_suggested_for_me(world, officer_client):
    colleague = make_user("Campus Action Officer", world.campus_a, world.ict)
    mine = make_incident(world)
    mine_service = make_service(world)
    theirs = make_incident(world)
    make_incident(world)
    SuggestedResolver.objects.create(incident=mine, resolver=world.officer)
    SuggestedResolver.objects.create(
        service_request=mine_service, resolver=world.officer
    )
    SuggestedResolver.objects.create(incident=theirs, resolver=colleague)

    response = officer_client.get(reverse("campus-queue-summary"))

    assert response.status_code == 200
    assert response.data["suggested_for_me"] == 2


def test_summary_badge_follows_the_assigned_filter(world, officer_client):
    waiting = make_incident(world)
    SuggestedResolver.objects.create(incident=waiting, resolver=world.officer)
    url = reverse("campus-queue-summary")

    unassigned = officer_client.get(url, {"assigned": "unassigned"})
    mine = officer_client.get(url, {"assigned": "me"})

    assert unassigned.data["suggested_for_me"] == 1
    assert mine.data["suggested_for_me"] == 0