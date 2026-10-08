import pytest

from ismp.models import Category, Subcategory


@pytest.mark.django_db
def test_subcategory_belongs_to_category_and_has_priority_and_sla():
    category = Category.objects.create(
        name="ICT"
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )

    assert subcategory.category == category
    assert subcategory.name == "Individual Hardware"
    assert subcategory.priority == "P3"
    assert subcategory.sla == "24 hours"