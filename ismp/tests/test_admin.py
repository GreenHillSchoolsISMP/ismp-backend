import pytest
from django.contrib import admin

from ismp.models import (
    Category,
    Subcategory,
    Campus,
    Incident,
)


@pytest.mark.django_db
def test_incident_configuration_models_are_registered_in_admin():

    assert Category in admin.site._registry
    assert Subcategory in admin.site._registry
    assert Campus in admin.site._registry
    assert Incident in admin.site._registry


@pytest.mark.django_db
def test_subcategory_admin_displays_configuration_fields():

    subcategory_admin = admin.site._registry[Subcategory]

    assert subcategory_admin.list_display == (
        "name",
        "category",
        "priority",
        "sla",
    )


@pytest.mark.django_db
def test_category_admin_displays_category_fields():

    category_admin = admin.site._registry[Category]

    assert category_admin.list_display == (
        "name",
        "description",
    )


@pytest.mark.django_db
def test_incident_admin_displays_tracking_fields():

    incident_admin = admin.site._registry[Incident]

    assert incident_admin.list_display == (
        "ticket_number",
        "title",
        "category",
        "subcategory",
        "campus",
        "priority",
        "status",
        "created_at",
    )


@pytest.mark.django_db
def test_incident_admin_supports_search_and_filtering():

    incident_admin = admin.site._registry[Incident]

    assert incident_admin.search_fields == (
        "ticket_number",
        "title",
    )

    assert incident_admin.list_filter == (
        "status",
        "priority",
        "category",
        "campus",
    )