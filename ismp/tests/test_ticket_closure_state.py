"""One answer to "is this ticket closed?", for every path and every screen.

The status and ``closed_at`` are written together by the shared closure
writer, and the queue, search, detail, tracking, tracker, summary and export
surfaces all read the state from the same mapping, so a closed ticket can
never show "awaiting confirmation".
"""

from io import StringIO

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.admin import IncidentAdminForm
from ismp.campus_queue import _serialize_incident, _serialize_service, get_queue_scope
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
from ismp.public_tracking import public_progress, public_stage_dates
from ismp.queue_summary import count_by_state
from ismp.ticket_export import export_table
from ismp.ticket_progress_tracker import get_tracker_progress
from ismp.ticket_search import (
    _annotate_escalations,
    serialize_incident_row,
    serialize_service_row,
)

User = get_user_model()
REPAIR_COMMAND = "repair_ticket_closure_state"


@pytest.fixture
def closure_world(db):
    department = Department.objects.create(name="Closure Department")
    campus = Campus.objects.create(name="Closure Campus")
    category = Category.objects.create(department=department, name="Closure Category")
    subcategory = Subcategory.objects.create(
        category=category,
        name="Closure Subcategory",
        priority="P2",
        sla="8 hours",
    )
    requester = User.objects.create_user(
        username="closure-requester", password="test-password"
    )
    UserProfile.objects.create(user=requester, role="Staff")
    officer = User.objects.create_user(
        username="closure-officer", password="test-password"
    )
    UserProfile.objects.create(
        user=officer,
        role="Campus Action Officer",
        campus=campus,
        department=department,
    )
    resolved_at = timezone.now()
    incident = Incident.objects.create(
        requester=requester,
        assigned_to=officer,
        accepted_at=resolved_at,
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Broken window",
        location="Block C",
        description="A window is cracked.",
        priority="P2",
        sla="8 hours",
        ticket_number="INC-CLOSURE-0001",
        status="RESOLVED",
        resolution_summary="Replaced the pane.",
        resolved_at=resolved_at,
    )
    service_request = ServiceRequest.objects.create(
        requester=requester,
        assigned_to=officer,
        accepted_at=resolved_at,
        department=department,
        campus=campus,
        category="Carpentry",
        title="Fix a door",
        service_location="Block C",
        description="The door does not close.",
        urgency="HIGH",
        reportedBy="Requester",
        ticketNumber="REQ-CLOSURE-0001",
        ticket_type="SERVICE",
        status="RESOLVED",
        resolution_summary="Adjusted the hinge.",
        resolved_at=resolved_at,
    )
    return {
        "department": department,
        "campus": campus,
        "requester": requester,
        "officer": officer,
        "incident": incident,
        "service_request": service_request,
    }


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def _annotated_incident(incident):
    """The row search reads, with the escalation flags the endpoint annotates."""

    return _annotate_escalations(Incident.objects.filter(pk=incident.pk)).get()


def state_words(ticket):
    """What every surface says about the ticket, in one dict.

    Keys are the places people read the state; values are the words they see.
    """

    now = timezone.now()
    if isinstance(ticket, Incident):
        row = _serialize_incident(ticket, now)
        search = serialize_incident_row(_annotated_incident(ticket), now)
        progress = get_tracker_progress("incident", ticket)
        dates = public_stage_dates(ticket)
    else:
        row = _serialize_service(ticket, now)
        search = serialize_service_row(ticket, now)
        progress = get_tracker_progress("service", ticket)
        dates = None
    header, body = export_table([row])
    exported_state = dict(zip(header, body[0]))["State"]
    return {
        "queue": row["state_label"],
        "queue_closed": row["closed"],
        "queue_awaiting": row["awaiting_confirmation"],
        "search": search["state_label"],
        "export": exported_state,
        "tracker": progress["current_stage"],
        "closed_at": dates["closed"] if dates is not None else row["closed_at"],
    }


def closed_by_counts(user):
    """The queue summary, as ``{state: count}`` inside the officer's scope."""

    _, scope = get_queue_scope(user)
    params = {"assigned": None, "kind": None, "user": user}
    return count_by_state(scope, params)


def run_repair(*args):
    out = StringIO()
    call_command(REPAIR_COMMAND, *args, stdout=out)
    return out.getvalue()


def save_in_admin(incident, **updates):
    """Save an existing incident through the Django admin change form."""

    from django.forms.models import model_to_dict

    data = model_to_dict(incident)
    data.update(updates)
    form = IncidentAdminForm(data=data, instance=incident)
    assert form.is_valid(), form.errors
    obj = form.save(commit=False)
    user, _created = User.objects.get_or_create(username="closure-admin")
    user.is_staff = True
    user.is_superuser = True
    user.save()
    request = RequestFactory().post("/")
    request.user = user
    admin.site._registry[Incident].save_model(request, obj, form, change=True)
    return Incident.objects.get(pk=incident.pk)


def test_confirming_in_the_app_closes_the_ticket(closure_world):
    incident = closure_world["incident"]

    response = client_for(closure_world["requester"]).post(
        reverse("ticket-confirm", args=[incident.ticket_number])
    )

    assert response.status_code == 200
    incident.refresh_from_db()
    assert incident.status == "CLOSED"
    assert incident.closed_at is not None
    words = state_words(incident)
    assert words["queue"] == "Closed"
    assert words["search"] == "Closed"
    assert words["export"] == "Closed"
    assert words["tracker"] == "Closed"
    assert words["closed_at"] is not None
    assert words["queue_closed"] is True
    assert words["queue_awaiting"] is False


def test_confirming_from_the_email_link_closes_the_ticket(closure_world):
    from ismp.ticket_feedback import feedback_token

    incident = closure_world["incident"]
    url = reverse(
        "feedback-link-confirm", args=[feedback_token(incident.ticket_number)]
    )

    response = APIClient().post(url)

    assert response.status_code == 200
    incident.refresh_from_db()
    assert incident.status == "CLOSED"
    assert incident.closed_at is not None
    assert state_words(incident)["queue"] == "Closed"


def test_confirming_closes_a_service_request_too(closure_world):
    service_request = closure_world["service_request"]

    response = client_for(closure_world["requester"]).post(
        reverse("ticket-confirm", args=[service_request.ticketNumber])
    )

    assert response.status_code == 200
    service_request.refresh_from_db()
    assert service_request.status == "CLOSED"
    assert service_request.closed_at is not None
    words = state_words(service_request)
    assert words["queue"] == "Closed"
    assert words["search"] == "Closed"
    assert words["export"] == "Closed"
    assert words["tracker"] == "Closed"
    assert words["queue_awaiting"] is False


def test_automatic_closure_sets_the_status_and_the_date(closure_world):
    from datetime import timedelta

    incident = closure_world["incident"]
    incident.resolved_at = timezone.now() - timedelta(hours=49)
    incident.save(update_fields=["resolved_at"])

    call_command("close_resolved_tickets", stdout=StringIO())

    incident.refresh_from_db()
    assert incident.status == "CLOSED"
    assert incident.closed_at is not None
    summary = closed_by_counts(closure_world["officer"])
    assert summary["CLOSED"] == 1
    assert summary["RESOLVED"] == 1  # the service request is still waiting
    assert state_words(incident)["queue"] == "Closed"


def test_a_resolved_ticket_that_was_not_closed_awaits_confirmation(closure_world):
    incident = closure_world["incident"]

    words = state_words(incident)

    assert words["queue"] == "Resolved"
    assert words["queue_awaiting"] is True
    assert words["queue_closed"] is False
    assert words["closed_at"] is None


def test_reopening_a_resolved_ticket_clears_the_awaiting_state(closure_world):
    incident = closure_world["incident"]
    client = client_for(closure_world["requester"])

    client.post(
        reverse("ticket-reopen", args=[incident.ticket_number]),
        {"reason": "The window still rattles."},
        format="json",
    )

    incident.refresh_from_db()
    words = state_words(incident)
    assert incident.status == "IN_PROGRESS"
    assert incident.closed_at is None
    assert words["queue"] == "In Progress"
    assert words["queue_closed"] is False
    assert words["queue_awaiting"] is False


def test_reopening_a_closed_ticket_is_refused(closure_world):
    """Current behaviour, recorded so a change to it cannot slip in unnoticed."""

    incident = closure_world["incident"]
    client = client_for(closure_world["requester"])
    client.post(reverse("ticket-confirm", args=[incident.ticket_number]))

    response = client.post(
        reverse("ticket-reopen", args=[incident.ticket_number]),
        {"reason": "The window still rattles."},
        format="json",
    )

    assert response.status_code == 409
    incident.refresh_from_db()
    assert incident.status == "CLOSED"
    assert state_words(incident)["queue"] == "Closed"


def test_closing_in_the_admin_stamps_the_closure_time(closure_world):
    incident = closure_world["incident"]

    saved = save_in_admin(incident, status="CLOSED")

    assert saved.status == "CLOSED"
    assert saved.closed_at is not None
    assert state_words(saved)["queue"] == "Closed"


def test_closing_in_the_admin_twice_keeps_the_first_closure_time(closure_world):
    incident = closure_world["incident"]
    first = save_in_admin(incident, status="CLOSED")

    second = save_in_admin(first, title="Broken window, inspected again")

    assert second.closed_at == first.closed_at


def test_repair_command_stamps_a_closed_ticket_without_a_date(closure_world):
    incident = closure_world["incident"]
    Incident.objects.filter(pk=incident.pk).update(status="CLOSED", closed_at=None)

    report = run_repair()
    incident.refresh_from_db()
    assert "closed_without_date" in report
    assert incident.closed_at is None  # nothing written without --apply

    applied = run_repair("--apply")
    incident.refresh_from_db()
    assert "applied=True" in applied
    assert incident.status == "CLOSED"
    assert incident.closed_at is not None


def test_repair_command_clears_a_stale_closure_date(closure_world):
    incident = closure_world["incident"]
    # A ticket closed once, reopened, and being worked on again.
    Incident.objects.filter(pk=incident.pk).update(
        status="IN_PROGRESS", closed_at=timezone.now()
    )

    run_repair("--apply")

    incident.refresh_from_db()
    assert incident.closed_at is None
    assert incident.status == "IN_PROGRESS"


def test_repair_command_leaves_consistent_tickets_alone(closure_world):
    incident = closure_world["incident"]
    client_for(closure_world["requester"]).post(
        reverse("ticket-confirm", args=[incident.ticket_number])
    )
    incident.refresh_from_db()

    report = run_repair("--apply")

    incident.refresh_from_db()
    assert "needing_repair=0" in report
    assert incident.status == "CLOSED"
    assert incident.closed_at is not None
    assert not TicketAuditEntry.objects.filter(
        incident=incident, action=TicketAuditEntry.ACTION_AUTO_CLOSED
    ).exists()


def test_the_public_tracker_reports_the_closed_stage(closure_world):
    incident = closure_world["incident"]
    client_for(closure_world["requester"]).post(
        reverse("ticket-confirm", args=[incident.ticket_number])
    )
    incident.refresh_from_db()

    progress = public_progress(incident)

    assert progress["current_stage"] == "Closed"
    assert progress["stages"][-1]["stage"] == "Closed"
    assert progress["stages"][-1]["reached"] is True


def test_the_ticket_detail_reports_a_closed_ticket(closure_world):
    incident = closure_world["incident"]
    client_for(closure_world["requester"]).post(
        reverse("ticket-confirm", args=[incident.ticket_number])
    )

    response = client_for(closure_world["officer"]).get(
        reverse("ticket-details", args=[incident.ticket_number])
    )

    assert response.status_code == 200
    assert response.json()["status"] == "CLOSED"
    assert response.json()["closed"] is True
    assert response.json()["awaiting_confirmation"] is False


def test_the_closed_helper_agrees_with_the_state_mapping(closure_world):
    from ismp.ticket_state import is_awaiting_confirmation, is_closed

    incident = closure_world["incident"]
    assert is_closed(incident) is False
    assert is_awaiting_confirmation(incident) is True

    incident.status = "CLOSED"
    assert is_closed(incident) is True
    assert is_awaiting_confirmation(incident) is False
