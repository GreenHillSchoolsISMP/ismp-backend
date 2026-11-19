import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.audit import record_audit
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)

pytestmark = pytest.mark.django_db
User = get_user_model()


def person(name, role, campus=None, department=None):
    user = User.objects.create_user(name, email=f"{name}@example.com", password="x")
    UserProfile.objects.update_or_create(
        user=user,
        defaults={"role": role, "campus": campus, "department": department, "full_name": name.title()},
    )
    return user


@pytest.fixture
def world():
    class W:
        pass

    w = W()
    w.department = Department.objects.create(name="ICT")
    w.other_department = Department.objects.create(name="Estates")
    w.campus = Campus.objects.create(name="Kibuli")
    category = Category.objects.create(department=w.department, name="Network")
    w.sub = Subcategory.objects.create(category=category, name="Wi-Fi", priority="P3", sla="24 hours")
    w.category = category
    w.requester = person("requester", "Staff", w.campus, w.department)
    w.officer = person("officer", "Campus Action Officer", w.campus, w.department)
    w.outsider = person("outsider", "Campus Action Officer", w.campus, w.other_department)
    w.admin = person("admin", "Administrator")
    w.incident = Incident.objects.create(
        requester=w.requester, category=category, subcategory=w.sub, campus=w.campus,
        department=w.department, title="Wi-Fi down", location="Library", description="No signal since 8am.",
        priority="P3", sla="24 hours", ticket_number="INC-1", status="IN_PROGRESS",
        assigned_to=w.officer, accepted_at=timezone.now(),
    )
    return w


def get(user, number="INC-1"):
    client = APIClient()
    client.force_authenticate(user)
    return client.get(reverse("ticket-details", args=[number]))


def test_the_team_sees_the_description_the_requester_and_the_dates(world):
    response = get(world.officer)
    assert response.status_code == 200
    data = response.data
    assert data["description"] == "No signal since 8am."
    assert data["raised_by"] == "Requester"
    assert data["raised_by_email"] == "requester@example.com"
    assert data["location"] == "Library"
    assert data["category"] == "Network" and data["subcategory"] == "Wi-Fi"
    assert data["accepted_at"] is not None


def test_the_history_lists_what_was_done_newest_first(world):
    record_audit("incident", world.incident, world.officer, TicketAuditEntry.ACTION_PRIORITY_CHANGED,
                 field="priority", old_value="P3", new_value="P1", reason="Exams tomorrow")
    record_audit("incident", world.incident, world.admin, TicketAuditEntry.ACTION_STATUS_CHANGED,
                 field="status", old_value="OPEN", new_value="IN_PROGRESS")

    history = get(world.officer).data["history"]

    assert [row["label"] for row in history][:2] == ["Status changed", "Priority changed"]
    priority = history[1]
    assert priority["change"] == "Medium → Critical"
    assert history[0]["change"] == "Open → In progress"
    assert priority["by"] == "Officer" and priority["reason"] == "Exams tomorrow"


def test_the_start_of_history_marker_is_not_shown(world):
    record_audit("incident", world.incident, None, TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED,
                 field="status", new_value="OPEN")
    assert get(world.officer).data["history"] == []


def test_someone_outside_the_campus_and_department_cannot_open_it(world):
    assert get(world.outsider).status_code == 404


def test_a_requester_cannot_use_it(world):
    assert get(world.requester).status_code == 403


def test_an_administrator_can_open_any_ticket(world):
    assert get(world.admin).status_code == 200


def test_a_service_request_is_described_too(world):
    ServiceRequest.objects.create(
        ticket_type="SERVICE", ticketNumber="REQ-1", category="IT", title="Laptop",
        description="Need a laptop for the new teacher.", reportedBy="requester",
        requester=world.requester, campus=world.campus, department=world.department,
        status="SUBMITTED",
    )
    data = get(world.officer, "REQ-1").data
    assert data["kind"] == "service"
    assert data["description"] == "Need a laptop for the new teacher."
    assert data["raised_by_email"] == "requester@example.com"


def test_an_unknown_ticket_is_not_found(world):
    assert get(world.officer, "INC-404").status_code == 404
