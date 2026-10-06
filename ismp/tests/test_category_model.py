import pytest

from ismp.models import Category


@pytest.mark.django_db
def test_category_can_be_created():
    category = Category.objects.create(
        name="ICT"
    )

    assert category.name == "ICT"