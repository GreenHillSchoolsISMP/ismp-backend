"""Tests for the RootCauseAnalysis model (DH-03)."""

import itertools

import pytest
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    RootCauseAnalysis,
    Subcategory,
)

pytestmark = pytest.mark.django_db

_counter = itertools.count(1)


def make_incident():
    n = next(_counter)
    department = Department.objects.create(name=f"RCA Department {n}")
    campus = Campus.objects.create(name=f"RCA Campus {n}")
    category = Category.objects.create(
        department=department, name=f"RCA Category {n}"
    )
    subcategory = Subcategory.objects.create(
        category=category, name=f"RCA Subcategory {n}", priority="P1"
    )
    return Incident.objects.create(
        campus=campus,
        department=department,
        category=category,
        subcategory=subcategory,
        title=f"Major incident {n}",
        location="Main block",
        description="Campus outage",
        priority="P1",
        sla="2-4 hours",
        ticket_number=f"RCA-INC-{n}",
        status="OPEN",
    )


def test_new_rca_starts_as_a_draft():
    rca = RootCauseAnalysis.objects.create(incident=make_incident())

    assert rca.status == RootCauseAnalysis.STATUS_DRAFT
    assert rca.root_cause == ""
    assert rca.impact == ""
    assert rca.corrective_actions == ""
    assert rca.submitted_at is None
    assert rca.reviewed_by is None
    assert rca.reviewed_at is None
    assert rca.review_comment == ""


def test_rca_is_reachable_from_its_incident():
    incident = make_incident()
    rca = RootCauseAnalysis.objects.create(incident=incident)

    assert incident.rca == rca


def test_an_incident_can_have_only_one_rca():
    incident = make_incident()
    RootCauseAnalysis.objects.create(incident=incident)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            RootCauseAnalysis.objects.create(incident=incident)


@pytest.mark.parametrize(
    "status, expected",
    [
        (RootCauseAnalysis.STATUS_DRAFT, False),
        (RootCauseAnalysis.STATUS_SUBMITTED, False),
        (RootCauseAnalysis.STATUS_RETURNED, False),
        (RootCauseAnalysis.STATUS_SIGNED_OFF, True),
    ],
)
def test_only_a_signed_off_rca_is_locked(status, expected):
    assert RootCauseAnalysis(status=status).is_locked is expected


def test_str_names_the_incident():
    incident = make_incident()
    rca = RootCauseAnalysis.objects.create(incident=incident)

    assert str(rca) == f"RCA for {incident.ticket_number}"


def test_an_incident_with_an_rca_cannot_be_deleted():
    incident = make_incident()
    RootCauseAnalysis.objects.create(incident=incident)

    with pytest.raises(ProtectedError):
        incident.delete()
