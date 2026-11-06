from concurrent.futures import ThreadPoolExecutor
import logging
from itertools import count
from threading import Barrier
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
import pytest

from ismp.auto_assignment import auto_assign
from ismp.models import (
    Campus,
    Category,
    Department,
    DepartmentAssignmentRotation,
    Incident,
    ResolverAvailability,
    ServiceRequest,
    Subcategory,
    UserProfile,
)
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE


_ticket_numbers = count(1)


def make_officer(username, campus, department, *, role="Campus Action Officer"):
    user = get_user_model().objects.create_user(username=username)
    UserProfile.objects.create(
        user=user,
        role=role,
        campus=campus,
        department=department,
    )
    return user


def make_incident(department, campus):
    category, _ = Category.objects.get_or_create(
        department=department,
        name="Round robin electrical",
    )
    subcategory, _ = Subcategory.objects.get_or_create(
        category=category,
        name="Round robin lighting",
        defaults={"priority": "P3", "sla": "24 hours"},
    )
    return Incident.objects.create(
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Round robin test",
        location="Block A",
        description="A test incident.",
        priority="P3",
        sla="24 hours",
        ticket_number=f"INC-RR-{next(_ticket_numbers):06d}",
    )


def make_service_request(department, campus):
    return ServiceRequest.objects.create(
        ticket_type="SERVICE",
        department=department,
        campus=campus,
        category="Electrical",
        description="A test service request.",
        reportedBy="Test requester",
    )


@pytest.fixture
def assignment_world(db):
    department = Department.objects.create(name="Round Robin Facilities")
    other_department = Department.objects.create(name="Round Robin ICT")
    campus = Campus.objects.create(name="Round Robin Main")
    other_campus = Campus.objects.create(name="Round Robin Annex")
    first = make_officer("rr-first", campus, department)
    second = make_officer("rr-second", campus, department)
    third = make_officer("rr-third", campus, department)
    campus_first = make_officer("rr-annex-first", other_campus, department)
    other_dept_first = make_officer("rr-ict-first", campus, other_department)
    department.assignment_method = Department.ASSIGNMENT_METHOD_ROUND_ROBIN
    department.save(update_fields=["assignment_method"])
    return {
        "department": department,
        "other_department": other_department,
        "campus": campus,
        "other_campus": other_campus,
        "first": first,
        "second": second,
        "third": third,
        "campus_first": campus_first,
        "other_dept_first": other_dept_first,
    }


@pytest.mark.django_db
def test_department_defaults_to_least_loaded():
    department = Department.objects.create(name="Default method department")

    department.refresh_from_db()
    assert (
        department.assignment_method
        == Department.ASSIGNMENT_METHOD_LEAST_LOADED
    )


@pytest.mark.django_db
def test_round_robin_rotates_and_wraps(assignment_world):
    world = assignment_world
    chosen = [
        auto_assign(
            KIND_INCIDENT,
            make_incident(world["department"], world["campus"]),
        )
        for _ in range(4)
    ]

    assert chosen == [
        world["first"],
        world["second"],
        world["third"],
        world["first"],
    ]
    rotation = DepartmentAssignmentRotation.objects.get(
        department=world["department"],
        campus=world["campus"],
    )
    assert rotation.last_resolver == world["first"]


@pytest.mark.django_db
def test_round_robin_rotation_is_separate_per_campus_and_department(
    assignment_world,
):
    world = assignment_world
    world["other_department"].assignment_method = (
        Department.ASSIGNMENT_METHOD_ROUND_ROBIN
    )
    world["other_department"].save(update_fields=["assignment_method"])

    assert auto_assign(
        KIND_INCIDENT,
        make_incident(world["department"], world["campus"]),
    ) == world["first"]
    assert auto_assign(
        KIND_INCIDENT,
        make_incident(world["department"], world["other_campus"]),
    ) == world["campus_first"]
    assert auto_assign(
        KIND_INCIDENT,
        make_incident(world["other_department"], world["campus"]),
    ) == world["other_dept_first"]

    assert DepartmentAssignmentRotation.objects.count() == 3


@pytest.mark.django_db
def test_round_robin_skips_unavailable_inactive_and_ineligible_resolvers(
    assignment_world,
):
    world = assignment_world
    make_officer(
        "rr-supervisor",
        world["campus"],
        world["department"],
        role="Department Supervisor",
    )
    world["first"].is_active = False
    world["first"].save(update_fields=["is_active"])
    ResolverAvailability.objects.create(
        user=world["second"],
        is_available=False,
    )

    ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, ticket) == world["third"]
    assert "1 other officer skipped" in ticket.routing_reason


@pytest.mark.django_db
def test_round_robin_skips_resolvers_at_their_ticket_cap(assignment_world):
    world = assignment_world
    occupied = make_incident(world["department"], world["campus"])
    occupied.assigned_to = world["first"]
    occupied.save(update_fields=["assigned_to"])
    ResolverAvailability.objects.create(
        user=world["first"],
        ticket_cap=1,
    )

    ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, ticket) == world["second"]


@pytest.mark.django_db
def test_round_robin_continues_after_last_resolver_becomes_unavailable(
    assignment_world,
):
    world = assignment_world
    first_ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, first_ticket) == world["first"]
    ResolverAvailability.objects.create(
        user=world["first"],
        is_available=False,
    )

    next_ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, next_ticket) == world["second"]


@pytest.mark.django_db
def test_round_robin_uses_same_strategy_for_service_requests(assignment_world):
    world = assignment_world
    incident = make_incident(world["department"], world["campus"])
    service_request = make_service_request(
        world["department"],
        world["campus"],
    )

    assert auto_assign(KIND_INCIDENT, incident) == world["first"]
    assert auto_assign(KIND_SERVICE, service_request) == world["second"]
    service_request.refresh_from_db()
    assert service_request.auto_assigned
    assert service_request.accepted_at is None


@pytest.mark.django_db
def test_no_eligible_resolver_does_not_advance_rotation(assignment_world):
    world = assignment_world
    first_ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, first_ticket) == world["first"]
    for user in (world["first"], world["second"], world["third"]):
        ResolverAvailability.objects.update_or_create(
            user=user,
            defaults={"is_available": False},
        )

    waiting = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, waiting) is None
    rotation = DepartmentAssignmentRotation.objects.get(
        department=world["department"],
        campus=world["campus"],
    )
    assert rotation.last_resolver == world["first"]

    ResolverAvailability.objects.filter(user=world["second"]).update(
        is_available=True
    )
    next_ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, next_ticket) == world["second"]


@pytest.mark.django_db
def test_failed_assignment_does_not_advance_rotation(assignment_world, caplog):
    world = assignment_world
    first_ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, first_ticket) == world["first"]
    failed_ticket = make_incident(world["department"], world["campus"])

    with mock.patch(
        "ismp.auto_assignment.record_audit",
        side_effect=RuntimeError("audit failure"),
    ):
        with caplog.at_level(logging.ERROR, logger="ismp.auto_assignment"):
            assert auto_assign(KIND_INCIDENT, failed_ticket) is None
    assert "Auto-assignment failed" in caplog.text

    failed_ticket.refresh_from_db()
    rotation = DepartmentAssignmentRotation.objects.get(
        department=world["department"],
        campus=world["campus"],
    )
    assert failed_ticket.assigned_to is None
    assert rotation.last_resolver == world["first"]

    next_ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, next_ticket) == world["second"]


@pytest.mark.django_db
def test_switching_methods_preserves_round_robin_position(assignment_world):
    world = assignment_world
    first_ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, first_ticket) == world["first"]
    second_workload = make_incident(
        world["department"],
        world["campus"],
    )
    second_workload.assigned_to = world["second"]
    second_workload.save(update_fields=["assigned_to"])

    world["department"].assignment_method = (
        Department.ASSIGNMENT_METHOD_LEAST_LOADED
    )
    world["department"].save(update_fields=["assignment_method"])
    least_loaded_ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, least_loaded_ticket) == world["third"]

    world["department"].assignment_method = (
        Department.ASSIGNMENT_METHOD_ROUND_ROBIN
    )
    world["department"].save(update_fields=["assignment_method"])
    resumed_ticket = make_incident(world["department"], world["campus"])
    assert auto_assign(KIND_INCIDENT, resumed_ticket) == world["second"]


@pytest.mark.django_db(transaction=True)
def test_concurrent_round_robin_assignments_use_distinct_positions(
    assignment_world,
):
    if connection.vendor != "postgresql":
        pytest.skip("SELECT FOR UPDATE concurrency requires PostgreSQL.")

    world = assignment_world
    tickets = [
        make_incident(world["department"], world["campus"])
        for _ in range(2)
    ]
    barrier = Barrier(2)
    department_id = world["department"].pk
    campus_id = world["campus"].pk
    ticket_ids = [ticket.pk for ticket in tickets]

    def assign(ticket_id):
        close_old_connections()
        try:
            ticket = Incident.objects.get(pk=ticket_id)
            barrier.wait()
            return auto_assign(KIND_INCIDENT, ticket).pk
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        resolver_ids = list(pool.map(assign, ticket_ids))

    assert set(resolver_ids) == {world["first"].pk, world["second"].pk}
    rotation = DepartmentAssignmentRotation.objects.get(
        department_id=department_id,
        campus_id=campus_id,
    )
    assert rotation.last_resolver_id in resolver_ids
