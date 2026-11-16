"""Queue summary: SLA breached, SLA at risk and resolved today."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db

TARGET_MINUTES = 240


@pytest.fixture
def world():
    department = Department.objects.create(name="Health Dept")
    campus = Campus.objects.create(name="Health Campus")
    category = Category.objects.create(department=department, name="Health Cat")
    subcategory = Subcategory.objects.create(
        category=category, name="Health Sub", priority="P2", sla="4 hours"
    )

    user = get_user_model().objects.create_user(
        username="health-admin", password="test-password"
    )
    UserProfile.objects.create(user=user, role="Administrator")
    client = APIClient()
    client.force_authenticate(user)

    counter = {"n": 0}

    def make_incident(status="OPEN", **clock):
        counter["n"] += 1
        incident = Incident.objects.create(
            department=department,
            category=category,
            subcategory=subcategory,
            campus=campus,
            title=f"Health ticket {counter['n']}",
            location="Block A",
            description="x",
            priority="P2",
            sla="4 hours",
            status=status,
            ticket_number=f"INC-HEALTH-{counter['n']:04d}",
        )
        # Set the clock directly so nothing recomputes it on save.
        Incident.objects.filter(pk=incident.pk).update(
            sla_target_minutes=TARGET_MINUTES, **clock
        )
        return incident

    return {"client": client, "make_incident": make_incident}


def summary(world):
    response = world["client"].get(reverse("campus-queue-summary"))
    assert response.status_code == 200
    return response.json()


def test_an_overdue_running_ticket_is_breached(world):
    now = timezone.now()
    world["make_incident"](sla_due_at=now - timedelta(days=30))

    body = summary(world)

    assert body["sla_breached"] == 1
    assert body["sla_at_risk"] == 0


def test_a_ticket_with_plenty_of_time_is_neither(world):
    now = timezone.now()
    world["make_incident"](sla_due_at=now + timedelta(days=30))

    body = summary(world)

    assert body["sla_breached"] == 0
    assert body["sla_at_risk"] == 0


def test_a_ticket_about_to_fall_due_is_at_risk(world):
    now = timezone.now()
    world["make_incident"](sla_due_at=now + timedelta(minutes=1))

    body = summary(world)

    assert body["sla_breached"] == 0
    assert body["sla_at_risk"] == 1


def test_a_paused_ticket_is_not_counted(world):
    now = timezone.now()
    world["make_incident"](
        sla_due_at=now - timedelta(days=30),
        sla_paused_at=now,
        sla_remaining_seconds=0,
    )

    body = summary(world)

    assert body["sla_breached"] == 0
    assert body["sla_at_risk"] == 0


def test_a_resolved_ticket_is_not_counted_as_breached(world):
    now = timezone.now()
    world["make_incident"](
        status="RESOLVED",
        sla_due_at=now - timedelta(days=30),
        resolved_at=now,
    )

    body = summary(world)

    assert body["sla_breached"] == 0


def test_resolved_today_counts_only_tickets_resolved_since_midnight(world):
    now = timezone.now()
    world["make_incident"](status="RESOLVED", resolved_at=now)
    world["make_incident"](
        status="RESOLVED", resolved_at=now - timedelta(days=2)
    )

    body = summary(world)

    assert body["resolved_today"] == 1


def test_a_ticket_resolved_today_but_reopened_is_not_counted(world):
    now = timezone.now()
    world["make_incident"](status="IN_PROGRESS", resolved_at=now)

    body = summary(world)

    assert body["resolved_today"] == 0


def test_the_existing_fields_are_still_there(world):
    body = summary(world)

    assert {"total", "suggested_for_me", "states"} <= set(body)