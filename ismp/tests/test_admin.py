from django.contrib import admin
from django.contrib.auth import get_user_model
from django.forms.models import model_to_dict
from django.test import RequestFactory

import pytest

from ismp.admin import IncidentAdminForm
from ismp.models import (
    Category,
    Subcategory,
    Campus,
    Department,
    Incident,
    TicketAuditEntry,
    UserProfile,
)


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