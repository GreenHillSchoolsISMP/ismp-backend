from datetime import timedelta
from itertools import count

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.forms.models import model_to_dict
from django.test import RequestFactory
from django.utils import timezone

import pytest

from ismp.admin import IncidentAdminForm
from ismp.models import (
    Category,
    Subcategory,
    Campus,
    Department,
    Incident,
    IncidentSlaEscalation,
    SLATarget,
    TicketAuditEntry,
    UserProfile,
)

_admin_test_users = count()


def _make_admin_incident(**overrides):
    department = Department.objects.create(
        name=f"Admin Transition Department {next(_admin_test_users)}"
    )
    campus = Campus.objects.create(
        name=f"Admin Transition Campus {next(_admin_test_users)}"
    )
    category = Category.objects.create(
        department=department,
        name=f"Admin Transition Category {next(_admin_test_users)}",
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name=f"Admin Transition Subcategory {next(_admin_test_users)}",
        priority="P2",
        sla="8 hours",
    )
    fields = {
        "department": department,
        "category": category,
        "subcategory": subcategory,
        "campus": campus,
        "title": "Admin transition test",
        "location": "Block A",
        "description": "A test incident.",
        "priority": "P2",
        "sla": "8 hours",
        "ticket_number": (
            f"INC-ADMIN-TRANSITION-{next(_admin_test_users):04d}"
        ),
    }
    fields.update(overrides)
    return Incident.objects.create(**fields)


def _save_incident_in_admin(incident, **updates):
    data = model_to_dict(incident)
    data.update(updates)
    form = IncidentAdminForm(data=data, instance=incident)
    assert form.is_valid(), form.errors
    obj = form.save(commit=False)
    user = get_user_model().objects.create_superuser(
        username=f"admin-transition-{next(_admin_test_users)}",
        email=f"admin-transition-{next(_admin_test_users)}@example.com",
        password="test-password",
    )
    request = RequestFactory().post("/")
    request.user = user
    admin.site._registry[Incident].save_model(
        request, obj, form, change=True
    )
    return obj


def _save_new_incident_in_admin(form):
    incident = form.save(commit=False)
    suffix = next(_admin_test_users)
    user = get_user_model().objects.create_user(
        username=f"admin-create-{suffix}",
        password="test-password",
    )
    request = RequestFactory().post("/")
    request.user = user
    admin.site._registry[Incident].save_model(
        request,
        incident,
        form,
        change=False,
    )
    return incident


@pytest.mark.django_db
def test_incident_configuration_models_are_registered_in_admin():

    assert Category in admin.site._registry
    assert Subcategory in admin.site._registry
    assert Campus in admin.site._registry
    assert Incident in admin.site._registry


@pytest.mark.django_db
def test_subcategory_admin_displays_configuration_fields():

    subcategory_admin = admin.site._registry[Subcategory]

    assert subcategory_admin.list_display == (
        "name",
        "category",
        "priority",
        "sla",
    )


@pytest.mark.django_db
def test_category_admin_displays_category_fields():

    category_admin = admin.site._registry[Category]

    assert category_admin.list_display == (
        "name",
        "description",
    )


@pytest.mark.django_db
def test_incident_admin_displays_tracking_fields():

    incident_admin = admin.site._registry[Incident]

    assert incident_admin.list_display == (
        "ticket_number",
        "title",
        "category",
        "subcategory",
        "campus",
        "priority",
        "status",
        "created_at",
    )


@pytest.mark.django_db
def test_incident_admin_supports_search_and_filtering():

    incident_admin = admin.site._registry[Incident]

    assert incident_admin.search_fields == (
        "ticket_number",
        "title",
    )

    assert incident_admin.list_filter == (
        "status",
        "priority",
        "category",
        "campus",
    )


@pytest.mark.django_db
@pytest.mark.parametrize("reason", (None, "", "   "))
def test_incident_admin_rejects_pending_parts_without_hold_reason(reason):
    department = Department.objects.create(name="Admin Hold Facilities")
    campus = Campus.objects.create(name="Admin Hold Campus")
    category = Category.objects.create(
        department=department,
        name="Admin Hold Electrical",
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Admin Hold Lighting",
        priority="P2",
        sla="8 hours",
    )
    incident = Incident.objects.create(
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Admin hold test",
        location="Block A",
        description="A light is out.",
        priority="P2",
        sla="8 hours",
        ticket_number="INC-ADMIN-HOLD-0001",
    )
    data = model_to_dict(incident)
    data["status"] = "PENDING_PARTS"
    if reason is not None:
        data["hold_reason"] = reason

    form = IncidentAdminForm(data=data, instance=incident)

    assert not form.is_valid()
    assert "hold_reason" in form.errors


@pytest.mark.django_db
def test_incident_admin_saves_valid_hold_reason_to_status_audit():
    department = Department.objects.create(name="Admin Valid Facilities")
    campus = Campus.objects.create(name="Admin Valid Campus")
    category = Category.objects.create(
        department=department,
        name="Admin Valid Electrical",
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Admin Valid Lighting",
        priority="P2",
        sla="8 hours",
    )
    incident = Incident.objects.create(
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Admin hold test",
        location="Block A",
        description="A light is out.",
        priority="P2",
        sla="8 hours",
        ticket_number="INC-ADMIN-HOLD-0002",
    )
    data = model_to_dict(incident)
    data.update(
        status="PENDING_PARTS",
        hold_reason="A replacement part is needed.",
    )
    form = IncidentAdminForm(data=data, instance=incident)
    assert form.is_valid(), form.errors

    updated_incident = form.save(commit=False)
    user = get_user_model().objects.create_superuser(
        username="admin-hold-user",
        email="admin-hold@example.com",
        password="test-password",
    )
    request = RequestFactory().post("/")
    request.user = user
    admin.site._registry[Incident].save_model(
        request,
        updated_incident,
        form,
        change=True,
    )

    transition = TicketAuditEntry.objects.get(
        incident=incident,
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
    )
    assert transition.new_value == "PENDING_PARTS"
    assert transition.reason == "A replacement part is needed."


@pytest.mark.django_db
def test_incident_admin_requires_reason_when_created_on_hold():
    department = Department.objects.create(name="Admin Create Facilities")
    campus = Campus.objects.create(name="Admin Create Campus")
    category = Category.objects.create(
        department=department,
        name="Admin Create Electrical",
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Admin Create Lighting",
        priority="P2",
        sla="8 hours",
    )
    existing = Incident.objects.create(
        department=department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Existing incident",
        location="Block A",
        description="A light is out.",
        priority="P2",
        sla="8 hours",
        ticket_number="INC-ADMIN-CREATE-0001",
    )
    data = model_to_dict(existing)
    data.update(
        ticket_number="INC-ADMIN-CREATE-0002",
        title="New held incident",
        status="PENDING_PARTS",
        hold_reason="A replacement part is needed.",
    )
    form = IncidentAdminForm(data=data, instance=Incident())
    assert form.is_valid(), form.errors

    incident = form.save(commit=False)
    user = get_user_model().objects.create_superuser(
        username="admin-create-hold-user",
        email="admin-create-hold@example.com",
        password="test-password",
    )
    request = RequestFactory().post("/")
    request.user = user
    admin.site._registry[Incident].save_model(
        request,
        incident,
        form,
        change=False,
    )
    assert incident.pk is not None
    assert Incident.objects.filter(pk=incident.pk).exists()

    marker = TicketAuditEntry.objects.get(
        incident=incident,
        action=TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED,
    )
    transition = TicketAuditEntry.objects.get(
        incident=incident,
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
    )
    assert marker.new_value == "OPEN"
    assert transition.old_value == "OPEN"
    assert transition.new_value == "PENDING_PARTS"
    assert transition.reason == "A replacement part is needed."


@pytest.mark.django_db
def test_incident_admin_creation_records_initial_status_history():
    existing = _make_admin_incident()
    data = model_to_dict(existing)
    data.update(
        ticket_number=f"INC-ADMIN-CREATE-{next(_admin_test_users):04d}",
        title="New ordinary incident",
        status="OPEN",
    )
    form = IncidentAdminForm(data=data, instance=Incident())
    assert form.is_valid(), form.errors

    incident = _save_new_incident_in_admin(form)

    assert Incident.objects.filter(pk=incident.pk).exists()
    marker = TicketAuditEntry.objects.get(
        incident=incident,
        action=TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED,
    )
    assert marker.new_value == "OPEN"
    assert not TicketAuditEntry.objects.filter(
        incident=incident,
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
    ).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("reason", (None, "", "   "))
def test_incident_admin_rejects_creation_on_hold_without_reason(reason):
    existing = _make_admin_incident()
    data = model_to_dict(existing)
    data.update(
        ticket_number=f"INC-ADMIN-CREATE-{next(_admin_test_users):04d}",
        status="PENDING_PARTS",
    )
    if reason is not None:
        data["hold_reason"] = reason
    form = IncidentAdminForm(data=data, instance=Incident())

    assert not form.is_valid()
    assert "hold_reason" in form.errors


@pytest.mark.django_db
def test_incident_admin_reassignment_starts_unpicked_episode_and_preserves_sla():
    old_assignee = get_user_model().objects.create_user(
        username="admin-old-assignee"
    )
    new_assignee = get_user_model().objects.create_user(
        username="admin-new-assignee"
    )
    due_at = timezone.now() - timedelta(hours=1)
    incident = _make_admin_incident(
        assigned_to=old_assignee,
        accepted_at=timezone.now(),
        sla_due_at=due_at,
        sla_breach_at=due_at,
        sla_escalation_episode=3,
        unpicked_since=None,
        unpicked_episode=2,
    )

    _save_incident_in_admin(incident, assigned_to=new_assignee.pk)

    incident.refresh_from_db()
    assert incident.assigned_to == new_assignee
    assert incident.accepted_at is None
    assert incident.unpicked_since is not None
    assert incident.unpicked_episode == 3
    assert incident.sla_escalation_episode == 4
    assert incident.sla_due_at == due_at
    assert incident.sla_breach_at == due_at


@pytest.mark.django_db
def test_incident_admin_acceptance_and_return_update_unpicked_timer():
    assignee = get_user_model().objects.create_user(
        username="admin-acceptance-assignee"
    )
    incident = _make_admin_incident(
        assigned_to=assignee,
        unpicked_since=timezone.now() - timedelta(minutes=10),
        unpicked_episode=4,
    )

    _save_incident_in_admin(
        incident,
        accepted_at=timezone.now().isoformat(),
    )
    incident.refresh_from_db()
    assert incident.unpicked_since is None
    assert incident.unpicked_episode == 5

    _save_incident_in_admin(
        incident,
        assigned_to="",
        accepted_at="",
    )
    incident.refresh_from_db()
    assert incident.assigned_to_id is None
    assert incident.accepted_at is None
    assert incident.unpicked_since is not None
    assert incident.unpicked_episode == 6
    assert incident.sla_escalation_episode == 2


@pytest.mark.django_db
def test_incident_admin_resolution_closure_and_reopening_update_episodes():
    target_incident = _make_admin_incident(
        status="IN_PROGRESS",
        assigned_to=None,
        accepted_at=None,
        unpicked_since=timezone.now() - timedelta(minutes=10),
    )
    SLATarget.objects.create(
        category=target_incident.category,
        priority=target_incident.priority,
        target_minutes=120,
    )
    old_deadline = timezone.now() - timedelta(hours=1)
    Incident.objects.filter(pk=target_incident.pk).update(
        sla_due_at=old_deadline,
        sla_breach_at=old_deadline,
    )
    target_incident.refresh_from_db()

    _save_incident_in_admin(target_incident, status="CLOSED")
    target_incident.refresh_from_db()
    assert target_incident.unpicked_since is None
    assert target_incident.unpicked_episode == 2

    _save_incident_in_admin(target_incident, status="IN_PROGRESS")
    target_incident.refresh_from_db()
    assert target_incident.status == "IN_PROGRESS"
    assert target_incident.unpicked_since is not None
    assert target_incident.unpicked_episode == 3
    assert target_incident.sla_escalation_episode == 2
    assert target_incident.sla_breach_at is None
    assert target_incident.sla_due_at > timezone.now()
    assert target_incident.sla_escalations.count() == 0