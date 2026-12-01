from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Service,
    ServiceRequest,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture
def place():
    department = Department.objects.create(name="ICT")
    campus = Campus.objects.create(name="Kibuli")
    category = Category.objects.create(department=department, name="Network")
    sub = Subcategory.objects.create(category=category, name="Wi-Fi", priority="P3", sla="24 hours")
    return department, campus, category, sub


def person(name, role, campus=None, department=None):
    user = User.objects.create_user(name, password="x")
    UserProfile.objects.update_or_create(
        user=user, defaults={"role": role, "campus": campus, "department": department}
    )
    return user


def incident(place, number="INC-1", **extra):
    department, campus, category, sub = place
    data = dict(
        category=category, subcategory=sub, campus=campus, department=department,
        title="Wi-Fi down", location="Lab", description="x", priority="P3",
        sla="24 hours", ticket_number=number,
    )
    data.update(extra)
    return Incident.objects.create(**data)


def run(*args):
    out = StringIO()
    call_command("check_ticket_routing", *args, stdout=out)
    return out.getvalue()


def staffed(place):
    department, campus, *_ = place
    person("officer", "Campus Action Officer", campus, department)
    person("supervisor", "Department Supervisor", campus, department)
    person("head", "Department Head", None, department)


def test_a_fully_staffed_place_is_reported_clean(place):
    staffed(place)
    incident(place)
    assert "Every open ticket can be reached" in run()


def test_a_place_with_no_officer_is_flagged(place):
    department, campus, *_ = place
    person("supervisor", "Department Supervisor", campus, department)
    person("head", "Department Head", None, department)
    incident(place)

    out = run()

    assert "no officer placed there" in out
    assert "no supervisor" not in out


def test_a_ticket_with_no_department_is_flagged(place):
    staffed(place)
    incident(place, department=None)
    assert "have no department" in run()


def test_resolved_tickets_are_ignored(place):
    incident(place, status="RESOLVED")
    assert "Every open ticket can be reached" in run()


def test_fix_gives_a_service_request_the_department_of_its_service(place):
    department, campus, *_ = place
    staffed(place)
    service = Service.objects.create(name="Laptop", description="x", department=department)
    ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE", ticketNumber="REQ-1", category="IT", title="Laptop",
        description="x", reportedBy="b", campus=campus, service=service,
    )
    assert "no department" in run()

    out = run("--fix")

    ticket.refresh_from_db()
    assert ticket.department == department
    assert "Repaired 1" in out
    assert "Every open ticket can be reached" in out


def test_fix_never_touches_anything_else(place):
    incident(place, department=None)
    before = Incident.objects.values("campus_id", "department_id", "assigned_to_id", "status")
    snapshot = list(before)
    run("--fix")
    assert list(Incident.objects.values("campus_id", "department_id", "assigned_to_id", "status")) == snapshot
