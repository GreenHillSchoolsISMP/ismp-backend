import pytest
from django.core.management import call_command

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Service,
    ServiceCategory,
    Subcategory,
)


def build_dirty_layout():
    dept = Department.objects.create(name="ICT")
    parent = Category.objects.create(department=dept, name="ICT")
    old = Category.objects.create(department=dept, name="Network & Connectivity")

    new_sub = Subcategory.objects.create(
        category=parent, name="Campus Outage", priority="P1", sla="2-4 hours"
    )
    old_sub = Subcategory.objects.create(
        category=old, name="Campus Outage", priority="P1", sla="2-4 hours"
    )

    campus = Campus.objects.create(name="Test Campus")
    incident = Incident.objects.create(
        department=dept,
        category=old,
        subcategory=old_sub,
        campus=campus,
        title="t",
        location="l",
        description="d",
        priority="P1",
        sla="2-4 hours",
        ticket_number="INC-20261021-0001",
    )

    svc_parent = ServiceCategory.objects.create(name="ICT")
    svc_old = ServiceCategory.objects.create(name="Hardware & Equipment")
    service = Service.objects.create(
        name="New staff hardware provisioning",
        description="x",
        category=svc_old,
        department=dept,
        approval_person="x",
        fulfilment_target="x",
    )
    return parent, new_sub, incident, svc_parent, service


@pytest.mark.django_db
def test_dry_run_changes_nothing():
    build_dirty_layout()
    before = (Category.objects.count(), Subcategory.objects.count())

    call_command("cleanup_legacy_catalogue")

    assert (Category.objects.count(), Subcategory.objects.count()) == before
    assert ServiceCategory.objects.count() == 2


@pytest.mark.django_db
def test_apply_removes_legacy_rows_and_keeps_tickets():
    parent, new_sub, incident, svc_parent, service = build_dirty_layout()

    call_command("cleanup_legacy_catalogue", "--apply")

    assert list(Category.objects.values_list("name", flat=True)) == ["ICT"]
    assert Subcategory.objects.count() == 1

    incident.refresh_from_db()
    assert incident.category == parent
    assert incident.subcategory == new_sub

    assert list(ServiceCategory.objects.values_list("name", flat=True)) == ["ICT"]
    service.refresh_from_db()
    assert service.category == svc_parent


@pytest.mark.django_db
def test_apply_twice_is_safe():
    build_dirty_layout()
    call_command("cleanup_legacy_catalogue", "--apply")
    call_command("cleanup_legacy_catalogue", "--apply")
    assert Category.objects.count() == 1