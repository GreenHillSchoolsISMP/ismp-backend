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


def backdate(incident, when):
    Incident.objects.filter(pk=incident.pk).update(created_at=when)


def march(day):
    from datetime import datetime
    from datetime import timezone as dt_timezone

    return datetime(2026, 3, day, 12, 0, tzinfo=dt_timezone.utc)


def make_breached_on(day):
    incident = make_incident(
        sla_due_at=timezone.now() - timedelta(hours=1),
        status="OPEN",
    )
    backdate(incident, march(day))
    return incident


def breached_count(**period):
    return sla_compliance(**period)["total"]["breached"]


def test_no_dates_counts_every_incident():
    for day in (1, 2, 3):
        make_breached_on(day)

    assert breached_count() == 3


def test_start_date_is_inclusive():
    for day in (1, 2, 3):
        make_breached_on(day)

    assert breached_count(start=march(2)) == 2


def test_end_date_is_exclusive():
    for day in (1, 2, 3):
        make_breached_on(day)

    assert breached_count(end=march(2)) == 1


def test_start_and_end_together_pick_a_window():
    for day in (1, 2, 3, 4):
        make_breached_on(day)

    assert breached_count(start=march(2), end=march(4)) == 2


def test_a_period_with_no_incidents_gives_zero_counts():
    make_breached_on(1)

    total = sla_compliance(start=march(10), end=march(20))["total"]

    assert total["breached"] == 0
    assert total["compliance_rate"] is None
