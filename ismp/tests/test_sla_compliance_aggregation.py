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


def groups_by_key(result):
    return {entry["group"]: entry for entry in result["groups"]}


def test_group_by_priority_splits_the_counts():
    now = timezone.now()
    hour = timedelta(hours=1)
    make_incident(priority="P1", sla_due_at=now - hour, status="OPEN")
    make_incident(priority="P1", sla_due_at=now + hour, status="OPEN")
    make_incident(
        priority="P2",
        sla_due_at=now,
        resolved_at=now - hour,
    )

    groups = groups_by_key(sla_compliance(group_by="priority", now=now))

    assert set(groups) == {"P1", "P2"}
    assert groups["P1"]["breached"] == 1
    assert groups["P1"]["pending"] == 1
    assert groups["P1"]["compliance_rate"] == 0.0
    assert groups["P2"]["met"] == 1
    assert groups["P2"]["compliance_rate"] == 100.0


def test_priority_groups_are_sorted():
    now = timezone.now()
    for priority in ("P3", "P1", "P2"):
        make_incident(
            priority=priority,
            sla_due_at=now + timedelta(hours=1),
            status="OPEN",
        )

    result = sla_compliance(group_by="priority", now=now)

    assert [entry["group"] for entry in result["groups"]] == [
        "P1",
        "P2",
        "P3",
    ]


def test_group_by_category_uses_the_category_id():
    now = timezone.now()
    hour = timedelta(hours=1)
    first = make_incident(
        category_name="Electrical",
        sla_due_at=now - hour,
        status="OPEN",
    )
    second = make_incident(
        category_name="Plumbing",
        sla_due_at=now + hour,
        status="OPEN",
    )

    groups = groups_by_key(sla_compliance(group_by="category", now=now))

    assert set(groups) == {first.category_id, second.category_id}
    assert groups[first.category_id]["breached"] == 1
    assert groups[second.category_id]["pending"] == 1


def test_groups_add_up_to_the_total():
    now = timezone.now()
    hour = timedelta(hours=1)
    make_incident(priority="P1", sla_due_at=now - hour, status="OPEN")
    make_incident(priority="P2", sla_due_at=now + hour, status="OPEN")
    make_incident(priority="P2", sla_due_at=None)

    result = sla_compliance(group_by="priority", now=now)

    for outcome in ("met", "breached", "pending", "not_measured"):
        assert (
            sum(entry[outcome] for entry in result["groups"])
            == result["total"][outcome]
        )


def test_grouping_respects_the_date_range():
    now = timezone.now()
    old = make_incident(
        priority="P1",
        sla_due_at=now - timedelta(hours=1),
        status="OPEN",
    )
    backdate(old, march(1))
    make_incident(
        priority="P2",
        sla_due_at=now - timedelta(hours=1),
        status="OPEN",
    )

    result = sla_compliance(
        group_by="priority",
        start=march(10),
        now=now,
    )

    assert [entry["group"] for entry in result["groups"]] == ["P2"]


def test_group_by_campus_uses_the_campus_id():
    now = timezone.now()
    hour = timedelta(hours=1)
    north = make_campus("North")
    south = make_campus("South")
    make_incident(campus=north, sla_due_at=now - hour, status="OPEN")
    make_incident(campus=north, sla_due_at=now + hour, status="OPEN")
    make_incident(campus=south, sla_due_at=now + hour, status="OPEN")

    groups = groups_by_key(sla_compliance(group_by="campus", now=now))

    assert set(groups) == {north.pk, south.pk}
    assert groups[north.pk]["breached"] == 1
    assert groups[north.pk]["pending"] == 1
    assert groups[south.pk]["pending"] == 1
    assert groups[south.pk]["compliance_rate"] is None


def test_group_with_no_incidents_is_not_listed():
    make_campus("Empty")

    result = sla_compliance(group_by="campus")

    assert result["groups"] == []


def test_invalid_group_by_is_rejected():
    with pytest.raises(ValueError) as error:
        sla_compliance(group_by="bogus")

    assert "campus, category, priority" in str(error.value)


def test_invalid_group_by_is_rejected_before_querying():
    make_incident(sla_due_at=timezone.now(), status="OPEN")

    with pytest.raises(ValueError):
        sla_compliance(group_by="")
