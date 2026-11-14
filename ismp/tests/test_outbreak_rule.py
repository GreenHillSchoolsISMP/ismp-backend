from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from ismp.models import Campus, Incident, OutbreakAlert, Subcategory
from ismp.outbreak import OUTBREAK_TITLE, check_outbreak

TICKETS = iter(range(1, 10_000))


@pytest.fixture
def setup(db):
    call_command("seed_initial_configuration")
    call_command("seed_escalation_matrix")
    sub = Subcategory.objects.get(
        category__department__name="Sickbay (Infirmary)",
        name="Routine Minor Injuries & Ailments",
    )
    campus_a = Campus.objects.create(name="Test Campus A", location="A")
    campus_b = Campus.objects.create(name="Test Campus B", location="B")
    return sub, campus_a, campus_b


def make_case(sub, campus, minutes_ago, title=OUTBREAK_TITLE):
    incident = Incident.objects.create(
        department=sub.category.department,
        category=sub.category,
        subcategory=sub,
        campus=campus,
        title=title,
        location="Sickbay",
        description="Student unwell",
        priority="P3",
        sla=sub.sla,
        ticket_number=f"TST-{next(TICKETS)}",
    )
    Incident.objects.filter(pk=incident.pk).update(
        created_at=timezone.now() - timedelta(minutes=minutes_ago)
    )
    incident.refresh_from_db()
    return incident


def test_two_cases_do_not_trigger(setup):
    sub, campus, _ = setup
    make_case(sub, campus, 30)
    last = make_case(sub, campus, 0)
    assert check_outbreak(last) is None
    assert OutbreakAlert.objects.count() == 0


def test_three_cases_create_both_p1_tickets(setup):
    sub, campus, _ = setup
    make_case(sub, campus, 90)
    make_case(sub, campus, 30)
    last = make_case(sub, campus, 0)

    alert = check_outbreak(last)

    assert alert is not None and alert.case_count == 3
    assert alert.kitchen_incident.priority == "P1"
    assert alert.kitchen_incident.subcategory.name == "Food Safety & Hazards"
    assert alert.facilities_incident.priority == "P1"
    assert alert.facilities_incident.subcategory.name == "Water Quality Testing"
    assert alert.kitchen_incident.campus == campus
    assert alert.sickbay_incidents.count() == 3


def test_cases_on_different_campuses_do_not_combine(setup):
    sub, campus_a, campus_b = setup
    make_case(sub, campus_a, 30)
    make_case(sub, campus_b, 20)
    last = make_case(sub, campus_a, 0)
    assert check_outbreak(last) is None


def test_cases_older_than_two_hours_are_ignored(setup):
    sub, campus, _ = setup
    make_case(sub, campus, 150)
    make_case(sub, campus, 30)
    last = make_case(sub, campus, 0)
    assert check_outbreak(last) is None


def test_other_titles_are_ignored(setup):
    sub, campus, _ = setup
    make_case(sub, campus, 30, title="Sprain or strain")
    make_case(sub, campus, 20, title="Sprain or strain")
    last = make_case(sub, campus, 0, title="Sprain or strain")
    assert check_outbreak(last) is None


def test_fourth_case_inside_cooldown_does_not_create_second_alert(setup):
    sub, campus, _ = setup
    make_case(sub, campus, 60)
    make_case(sub, campus, 30)
    third = make_case(sub, campus, 10)
    assert check_outbreak(third) is not None

    fourth = make_case(sub, campus, 0)
    assert check_outbreak(fourth) is None
    assert OutbreakAlert.objects.count() == 1

def test_free_text_titles_with_gastro_keywords_count(setup):
    sub, campus, _ = setup
    make_case(sub, campus, 40, title="Students vomiting after lunch")
    make_case(sub, campus, 20, title="Severe diarrhoea in Year 9")
    last = make_case(sub, campus, 0)  # the dedicated title

    alert = check_outbreak(last)

    assert alert is not None and alert.case_count == 3