import pytest
from django.core.management import call_command

from ismp.models import Category, Department, SlaDefaultTarget, SLATarget


@pytest.fixture
def ict(db):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(name="ICT", department=department)
    for priority, minutes in (("P1", 240), ("P2", 480)):
        SlaDefaultTarget.objects.update_or_create(
            priority=priority, defaults={"target_minutes": minutes}
        )
    return category


def test_seed_creates_targets_with_the_matrix_times(ict):
    call_command("seed_escalation_matrix")

    p1 = SLATarget.objects.get(category=ict, priority="P1")
    assert p1.unpicked_wait_minutes == 15
    assert p1.tier2_elapsed_minutes == 45
    assert p1.tier3_elapsed_minutes == 120
    # The clock keeps the platform default, it is not changed by the seed.
    assert p1.target_minutes == 240


def test_seed_is_safe_to_run_again(ict):
    call_command("seed_escalation_matrix")
    call_command("seed_escalation_matrix")

    assert SLATarget.objects.filter(category=ict).count() == 2


def test_seed_leaves_an_admin_configured_target_alone(ict):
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


def test_seed_can_be_limited_to_some_priorities(ict):
    call_command("seed_escalation_matrix", priorities="P1")

    assert SLATarget.objects.filter(category=ict).count() == 1
    assert SLATarget.objects.filter(category=ict, priority="P1").exists()


def test_seed_skips_a_priority_without_a_default_target(ict):
    SlaDefaultTarget.objects.filter(priority="P2").delete()

    call_command("seed_escalation_matrix")

    assert SLATarget.objects.filter(category=ict, priority="P2").count() == 0
    assert SLATarget.objects.filter(category=ict, priority="P1").count() == 1