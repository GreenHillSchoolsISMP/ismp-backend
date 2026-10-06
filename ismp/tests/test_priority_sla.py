import pytest

from ismp.models import Category, Subcategory
from ismp.services import determine_priority_and_sla


@pytest.mark.django_db
def test_priority_and_sla_are_determined_from_subcategory():

    category = Category.objects.create(
        name="ICT"
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )

    priority, sla = determine_priority_and_sla(
        subcategory
    )

    assert priority == "P3"
    assert sla == "24 hours"


@pytest.mark.django_db
def test_critical_subcategory_returns_p1_and_critical_sla():

    category = Category.objects.create(
        name="Security"
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Active Safety Breach",
        priority="P1",
        sla="Immediate (< 1 hour)",
    )

    priority, sla = determine_priority_and_sla(
        subcategory
    )

    assert priority == "P1"
    assert sla == "Immediate (< 1 hour)"