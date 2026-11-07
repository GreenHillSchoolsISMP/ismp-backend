import pytest
from django.utils import timezone

from ismp.audit import record_audit, record_status_change
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Subcategory,
    UserProfile,
)
from ismp.public_tracking import public_handler, public_progress, public_title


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


def test_unassigned_ticket_has_no_handler(make_incident):
    assert public_handler(make_incident()) is None


def test_handler_shows_first_name_and_department_only(
    make_incident, technician
):
    department = Department.objects.create(name="ICT Department")
    incident = make_incident(assigned_to=technician, department=department)

    assert public_handler(incident) == {
        "first_name": "Ivan",
        "role": "ICT Department",
    }


def test_handler_never_falls_back_to_the_username(
    make_incident, django_user_model
):
    user = django_user_model.objects.create_user(
        username="secret.login@example.com", password="pass12345"
    )

    assert public_handler(make_incident(assigned_to=user)) is None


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


def test_short_titles_are_kept_whole(make_incident):
    assert public_title(make_incident(title="Broken light")) == "Broken light"


def test_long_titles_are_cut_to_forty_characters(make_incident):
    shortened = public_title(make_incident(title="A" * 60))

    assert shortened == "A" * 40 + "…"


def test_progress_uses_the_same_shape_as_the_signed_in_tracker(make_incident):
    progress = public_progress(make_incident())

    for key in (
        "current_stage",
        "stages",
        "timeline",
        "current_stage_timestamp",
        "history_complete",
        "handler",
        "updates",
    ):
        assert key in progress
    assert progress["current_stage"] == "Reported"
    assert [s["stage"] for s in progress["stages"]] == [
        "Reported",
        "In Progress",
        "On Hold",
        "Resolved",
        "Closed",
    ]


def test_a_status_change_moves_the_stage_and_shows_in_updates(
    make_incident, technician
):
    incident = make_incident(status="IN_PROGRESS")
    record_status_change(
        "incident",
        incident,
        technician,
        "OPEN",
        "IN_PROGRESS",
        timezone.now(),
    )

    progress = public_progress(incident)

    assert progress["current_stage"] == "In Progress"
    assert progress["updates"][0]["type"] == "status_change"
    assert "In Progress" in progress["updates"][0]["note"]


def test_the_hold_reason_is_visible_in_updates(make_incident, technician):
    incident = make_incident(status="PENDING_PARTS")
    record_status_change(
        "incident",
        incident,
        technician,
        "OPEN",
        "PENDING_PARTS",
        timezone.now(),
        requester_visible_reason="Waiting for the replacement part.",
    )

    updates = public_progress(incident)["updates"]

    assert "Waiting for the replacement part." in updates[0]["note"]


def test_internal_audit_text_never_reaches_the_response(
    make_incident, technician
):
    incident = make_incident(assigned_to=technician)
    record_audit(
        "incident",
        incident,
        technician,
        "REASSIGNED",
        old_value="SECRET-OLD",
        new_value="SECRET-NEW",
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

    assert "SECRET" not in str(public_progress(incident))