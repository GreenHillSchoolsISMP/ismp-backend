import pytest
from django.core.management import call_command

from ismp.models import Category, Department, SlaDefaultTarget, SLATarget


def make_category(name):
    department = Department.objects.create(name=name)
    return Category.objects.create(name=name, department=department)


@pytest.fixture(autouse=True)
def default_targets(db):
    for priority, minutes in (
        ("P1", 240),
        ("P2", 480),
        ("P3", 1440),
        ("P4", 4320),
    ):
        SlaDefaultTarget.objects.update_or_create(
            priority=priority, defaults={"target_minutes": minutes}
        )


def test_emergency_rows_get_the_matrix_steps_and_baseline_unpicked_time():
    ict = make_category("ICT")

    call_command("seed_escalation_matrix")

    p1 = SLATarget.objects.get(category=ict, priority="P1")
    assert p1.unpicked_wait_minutes == 30
    assert p1.tier2_elapsed_minutes == 45
    assert p1.tier3_elapsed_minutes == 120
    # The clock keeps the platform default, it is not changed by the seed.
    assert p1.target_minutes == 240

    p2 = SLATarget.objects.get(category=ict, priority="P2")
    assert p2.unpicked_wait_minutes == 45
    assert p2.tier2_elapsed_minutes == 120


def test_low_priorities_only_get_the_24_hour_unpicked_rule():
    ict = make_category("ICT")

    call_command("seed_escalation_matrix")

    for priority in ("P3", "P4"):
        target = SLATarget.objects.get(category=ict, priority=priority)
        assert target.unpicked_wait_minutes == 1440
        assert target.tier2_elapsed_minutes is None
        assert target.tier3_elapsed_minutes is None


@pytest.mark.parametrize(
    "department, minutes",
    [
        ("Security", 10),
        ("Transport", 5),
        ("Sickbay (Infirmary)", 5),
        ("Student Affairs", 15),
        ("Boarding & Pastoral", 15),
        ("Kitchen & Catering", 30),
        ("ICT", 30),
    ],
)
def test_only_life_safety_departments_keep_the_faster_p1_assign_time(
    department, minutes
):
    category = make_category(department)

    call_command("seed_escalation_matrix")

    p1 = SLATarget.objects.get(category=category, priority="P1")
    assert p1.unpicked_wait_minutes == minutes


def test_seed_is_safe_to_run_again():
    ict = make_category("ICT")

    call_command("seed_escalation_matrix")
    call_command("seed_escalation_matrix")

    assert SLATarget.objects.filter(category=ict).count() == 4


def test_seed_leaves_an_admin_configured_target_alone():
    ict = make_category("ICT")
    target = SLATarget.objects.create(
        category=ict,
        priority="P1",
        target_minutes=300,
        tier2_elapsed_minutes=99,
    )

    call_command("seed_escalation_matrix")

    target.refresh_from_db()
    assert target.target_minutes == 300
    assert target.tier2_elapsed_minutes == 99
    assert target.tier3_elapsed_minutes is None
    assert target.unpicked_wait_minutes is None


def test_seed_can_be_limited_to_some_priorities():
    ict = make_category("ICT")

    call_command("seed_escalation_matrix", priorities="P1")

    assert SLATarget.objects.filter(category=ict).count() == 1
    assert SLATarget.objects.filter(category=ict, priority="P1").exists()


def test_seed_skips_a_priority_without_a_default_target():
    ict = make_category("ICT")
    SlaDefaultTarget.objects.filter(priority="P2").delete()

    call_command("seed_escalation_matrix")

    assert SLATarget.objects.filter(category=ict, priority="P2").count() == 0
    assert SLATarget.objects.filter(category=ict, priority="P1").count() == 1