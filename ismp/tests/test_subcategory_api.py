import pytest
from rest_framework.test import APIClient

from ismp.models import Category, Subcategory


@pytest.mark.django_db
def test_get_subcategories_for_selected_category():

    ict_category = Category.objects.create(
        name="ICT"
    )

    facilities_category = Category.objects.create(
        name="Facilities Management"
    )

    Subcategory.objects.create(
        category=ict_category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )

    Subcategory.objects.create(
        category=ict_category,
        name="Campus Outage",
        priority="P1",
        sla="2–4 hours",
    )

    Subcategory.objects.create(
        category=facilities_category,
        name="Routine Maintenance/Repair",
        priority="P3",
        sla="24–48 hours",
    )

    client = APIClient()

    response = client.get(
        f"/api/v1/categories/{ict_category.id}/subcategories/"
    )

    assert response.status_code == 200

    data = response.json()

    assert len(data) == 2

    assert data[0]["name"] == "Individual Hardware"
    assert data[0]["priority"] == "P3"
    assert data[0]["sla"] == "24 hours"

    assert data[1]["name"] == "Campus Outage"
    assert data[1]["priority"] == "P1"
    assert data[1]["sla"] == "2–4 hours"