"""Database tests for the SLA compliance aggregation (SLA-01)."""

import itertools
from datetime import timedelta

import pytest
from django.utils import timezone

from ismp.models import Campus, Category, Incident, Subcategory
from ismp.sla_compliance import sla_compliance

pytestmark = pytest.mark.django_db

_numbers = itertools.count(1)


def make_campus(name="North"):
    campus, _ = Campus.objects.get_or_create(
        name=name,
        defaults={"location": ""},
    )
    return campus


def make_incident(campus=None, category_name="Test category", **extra):
    category, _ = Category.objects.get_or_create(name=category_name)
    subcategory, _ = Subcategory.objects.get_or_create(
        category=category,
        name=f"{category_name} subcategory",
        defaults={"priority": "P3", "sla": "4 hours"},
    )
    values = {
        "category": category,
        "subcategory": subcategory,
        "campus": campus or make_campus(),
        "title": "Test incident",
        "location": "Block A",
        "description": "Test",
        "priority": "P3",
        "sla": "4 hours",
        "ticket_number": f"INC-S{next(_numbers):05d}",
    }
    values.update(extra)
    return Incident.objects.create(**values)


def test_no_incidents_gives_zero_counts_and_no_rate():
    result = sla_compliance()

    assert result["total"] == {
        "met": 0,
        "breached": 0,
        "pending": 0,
        "not_measured": 0,
        "compliance_rate": None,
    }
    assert "groups" not in result


def test_every_outcome_is_counted():
    now = timezone.now()
    hour = timedelta(hours=1)
    make_incident(sla_due_at=now - hour, resolved_at=now - 2 * hour)
    make_incident(sla_due_at=now - 2 * hour, resolved_at=now - hour)
    make_incident(sla_due_at=now - hour, status="OPEN")
    make_incident(sla_due_at=now + hour, status="IN_PROGRESS")
    make_incident(sla_due_at=None)

    total = sla_compliance(now=now)["total"]

    assert total["met"] == 1
    assert total["breached"] == 2
    assert total["pending"] == 1
    assert total["not_measured"] == 1


def test_compliance_rate_is_met_over_measured():
    now = timezone.now()
    hour = timedelta(hours=1)
    make_incident(sla_due_at=now - hour, resolved_at=now - 2 * hour)
    make_incident(sla_due_at=now - 2 * hour, resolved_at=now - hour)
    make_incident(sla_due_at=now - hour, status="OPEN")
    make_incident(sla_due_at=now + hour, status="OPEN")
    make_incident(sla_due_at=None)

    total = sla_compliance(now=now)["total"]

    # 1 met out of 3 measured; pending and not measured are left out.
    assert total["compliance_rate"] == 33.3


def test_rate_is_100_when_every_measured_incident_met_its_sla():
    now = timezone.now()
    make_incident(
        sla_due_at=now,
        resolved_at=now - timedelta(minutes=5),
    )
    make_incident(sla_due_at=now + timedelta(hours=1), status="OPEN")

    assert sla_compliance(now=now)["total"]["compliance_rate"] == 100.0


def test_deleted_incidents_are_excluded():
    now = timezone.now()
    make_incident(sla_due_at=now - timedelta(hours=1), status="OPEN")
    make_incident(
        sla_due_at=now - timedelta(hours=1),
        status="OPEN",
        deleted_at=now,
    )

    assert sla_compliance(now=now)["total"]["breached"] == 1
