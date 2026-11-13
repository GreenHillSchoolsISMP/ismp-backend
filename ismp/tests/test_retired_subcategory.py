import pytest

from ismp.models import Category, Department, Incident, Subcategory
from ismp.serializers import IncidentSerializer

pytestmark = pytest.mark.django_db


@pytest.fixture
def category():
    department, _ = Department.objects.get_or_create(
        name="Test Department", defaults={"description": ""}
    )
    return Category.objects.create(
        department=department, name="Test Department", description=""
    )


def _subcategory(category, name, is_active):
    return Subcategory.objects.create(
        category=category,
        name=name,
        priority="P3",
        sla="24 hours",
        is_active=is_active,
    )


def test_retired_subcategory_is_rejected_for_new_reports(category):
    retired = _subcategory(category, "Retired", is_active=False)

    serializer = IncidentSerializer(data={"subcategory": retired.pk})
    serializer.is_valid()

    assert "subcategory" in serializer.errors
    assert "no longer available" in str(serializer.errors["subcategory"])


def test_active_subcategory_is_accepted(category):
    active = _subcategory(category, "Active", is_active=True)

    serializer = IncidentSerializer(data={"subcategory": active.pk})
    serializer.is_valid()

    assert "subcategory" not in serializer.errors


def test_old_ticket_keeps_its_retired_subcategory(category):
    retired = _subcategory(category, "Retired", is_active=False)
    incident = Incident(subcategory=retired)

    serializer = IncidentSerializer(
        instance=incident, data={"subcategory": retired.pk}, partial=True
    )
    serializer.is_valid()

    assert "subcategory" not in serializer.errors