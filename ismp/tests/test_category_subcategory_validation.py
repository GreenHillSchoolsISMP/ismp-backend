import pytest

from ismp.models import Category, Subcategory
from ismp.services import validate_category_subcategory


@pytest.mark.django_db
def test_subcategory_is_valid_for_selected_category():

    category = Category.objects.create(
        name="ICT"
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )

    result = validate_category_subcategory(
        category,
        subcategory
    )

    assert result is True


@pytest.mark.django_db
def test_subcategory_is_invalid_for_wrong_category():

    ict_category = Category.objects.create(
        name="ICT"
    )

    facilities_category = Category.objects.create(
        name="Facilities Management"
    )

    subcategory = Subcategory.objects.create(
        category=facilities_category,
        name="Routine Maintenance/Repair",
        priority="P3",
        sla="24–48 hours",
    )

    result = validate_category_subcategory(
        ict_category,
        subcategory
    )

    assert result is False