from datetime import timedelta

import pytest
from django.utils import timezone
from ismp.public_tracking import public_title

from ismp.audit import record_audit
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)
from ismp.public_tracking import public_handler, public_progress, public_updates


@pytest.fixture
def make_incident(db):
    campus = Campus.objects.create(name="Public Campus", location="Kampala")
    category = Category.objects.create(name="Public Category")
    subcategory = Subcategory.objects.create(
        category=category, name="Public Sub", priority="P3", sla="24 hours"
    )
    counter = {"n": 0}

    def _make(**extra):
        counter["n"] += 1
        data = {
            "category": category,
            "subcategory": subcategory,
            "campus": campus,
            "title": "Public test",
            "location": "Library",
            "description": "Testing.",
            "priority": "P3",
            "sla": "24 hours",
            "ticket_number": f"INC-20261030-{counter['n']:04d}",
        }
        data.update(extra)
        return Incident.objects.create(**data)

    return _make


@pytest.fixture
def technician(django_user_model):
    user = django_user_model.objects.create_user(
        username="ivan.tech@example.com", password="pass12345"
    )
    UserProfile.objects.update_or_create(
        user=user, defaults={"full_name": "Ivan Mukasa"}
    )
    return user


def labels(incident):
    return [update["label"] for update in public_updates(incident)]


def test_unassigned_ticket_has_no_handler(make_incident):
    assert public_handler(make_incident()) is None


def test_handler_shows_first_name_and_team_only(make_incident, technician):
    department = Department.objects.create(name="ICT Department")
    incident = make_incident(assigned_to=technician, department=department)

    handler = public_handler(incident)

    assert handler == {"first_name": "Ivan", "role": "ICT Department"}


def test_handler_never_falls_back_to_the_username(
    make_incident, django_user_model
):
    user = django_user_model.objects.create_user(
        username="secret.login@example.com", password="pass12345"
    )
    incident = make_incident(assigned_to=user)

    assert public_handler(incident) is None


def test_handler_ignores_an_email_used_as_a_name(
    make_incident, django_user_model
):
    user = django_user_model.objects.create_user(
        username="someone", password="pass12345"
    )
    UserProfile.objects.update_or_create(
        user=user, defaults={"full_name": "someone@example.com"}
    )

    assert public_handler(make_incident(assigned_to=user)) is None


def test_timeline_starts_with_received(make_incident):
    assert labels(make_incident()) == ["Received"]


def test_timeline_shows_assignment_acceptance_and_status(
    make_incident, technician
):
    incident = make_incident(assigned_to=technician)
    record_audit("incident", incident, technician, "SELF_ASSIGNED")
    record_audit("incident", incident, technician, "ACCEPTED")
    record_audit(
        "incident",
        incident,
        technician,
        "STATUS_CHANGED",
        field="status",
        old_value="OPEN",
        new_value="IN_PROGRESS",
    )

    assert labels(incident) == [
        "Received",
        "Assigned to a technician",
        "Accepted by the technician",
        "In Progress",
    ]


def test_internal_text_never_reaches_the_timeline(make_incident, technician):
    incident = make_incident(assigned_to=technician)
    record_audit(
        "incident",
        incident,
        technician,
        "REASSIGNED",
        old_value="SECRET-OLD-HANDLER",
        new_value="SECRET-NEW-HANDLER",
        reason="SECRET-INTERNAL-REASON",
    )
    record_audit(
        "incident",
        incident,
        technician,
        "PRIORITY_CHANGED",
        field="priority",
        old_value="P3",
        new_value="P1",
        reason="SECRET-PRIORITY-REASON",
    )
    record_audit(
        "incident",
        incident,
        technician,
        "STATUS_CHANGED",
        field="status",
        new_value="SECRET-FREE-TEXT",
    )
    record_audit("incident", incident, technician, "SOME_FUTURE_ACTION")

    updates = public_updates(incident)

    assert "SECRET" not in str(updates)
    assert labels(incident) == ["Received", "Assigned to a technician"]


def test_repeated_reassignments_read_as_one_step(make_incident, technician):
    incident = make_incident(assigned_to=technician)
    record_audit("incident", incident, technician, "SELF_ASSIGNED")
    record_audit("incident", incident, technician, "REASSIGNED")
    record_audit("incident", incident, technician, "REASSIGNED")

    assert labels(incident) == ["Received", "Assigned to a technician"]


def test_resolved_comes_from_resolved_at_when_not_audited(make_incident):
    incident = make_incident(
        resolved_at=timezone.now() + timedelta(hours=1), status="RESOLVED"
    )

    assert labels(incident) == ["Received", "Resolved"]


def test_resolved_is_not_listed_twice(make_incident, technician):
    incident = make_incident(
        resolved_at=timezone.now() + timedelta(hours=1), status="RESOLVED"
    )
    record_audit(
        "incident",
        incident,
        technician,
        "STATUS_CHANGED",
        field="status",
        new_value="RESOLVED",
    )

    assert labels(incident).count("Resolved") == 1

def test_progress_has_a_date_for_each_stage_reached(make_incident, technician):
    incident = make_incident()
    record_audit(
        "incident",
        incident,
        technician,
        "STATUS_CHANGED",
        field="status",
        old_value="OPEN",
        new_value="IN_PROGRESS",
    )

    dates = public_progress(incident)["stage_dates"]

    assert dates["open"] == incident.created_at
    assert dates["in_progress"] is not None
    assert dates["pending"] is None
    assert dates["pending_parts"] is None
    assert dates["resolved"] is None
    assert dates["closed"] is None


def test_resolved_date_falls_back_to_resolved_at(make_incident):
    incident = make_incident(
        resolved_at=timezone.now() + timedelta(hours=1), status="RESOLVED"
    )

    dates = public_progress(incident)["stage_dates"]

    assert dates["resolved"] == incident.resolved_at


def test_updates_are_listed_newest_first(make_incident, technician):
    incident = make_incident(assigned_to=technician)
    record_audit("incident", incident, technician, "SELF_ASSIGNED")
    record_audit("incident", incident, technician, "ACCEPTED")

    updates = public_progress(incident)["updates"]

    assert [u["label"] for u in updates] == [
        "Accepted by the technician",
        "Assigned to a technician",
        "Received",
    ]

def test_short_titles_are_kept_whole(make_incident):
    assert public_title(make_incident(title="Broken light")) == "Broken light"


def test_long_titles_are_cut_to_forty_characters(make_incident):
    shortened = public_title(make_incident(title="A" * 60))

    assert shortened == "A" * 40 + "…"