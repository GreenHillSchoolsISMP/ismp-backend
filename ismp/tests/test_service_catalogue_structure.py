"""Checks on the service catalogue structure and the seed that loads it.

Replaces test_service_title_defaults.py.
"""

import pytest
from django.core.management import call_command

from ismp.management.commands.seed_service_catalogue import (
    CATALOGUE,
    SERVICE_DETAILS,
    SERVICE_SPECS,
)
from ismp.models import (
    Department,
    Service,
    ServiceCategory,
    ServiceSubcategory,
    ServiceTitleOption,
)
from ismp.service_catalogue_structure import (
    CATALOGUE_STRUCTURE,
    RETIRED_SERVICES,
)
from ismp.serviceformvalidation import (
    BOOLEAN_TYPES,
    DATE_TYPES,
    MULTI_SELECT_TYPES,
    NUMBER_TYPES,
    SELECT_TYPES,
    TEXT_TYPES,
)

# Fields every request form already has.
RESERVED_KEYS = {
    "title",
    "description",
    "campus",
    "required_by",
    "service_location",
    "urgency",
    "business_justification",
    "attachments",
    "category",
}
ALLOWED_TYPES = (
    TEXT_TYPES | NUMBER_TYPES | DATE_TYPES | SELECT_TYPES | MULTI_SELECT_TYPES
)


def _catalogue_names():
    return [
        name
        for (_approver, _target, _reqs, services) in CATALOGUE.values()
        for name in services
    ]


def _specs():
    return list(SERVICE_SPECS.values())


# --- Structure only: no database ---------------------------------------


def test_service_names_are_unique():
    names = _catalogue_names()
    assert len(names) == len(set(names))


def test_catalogue_and_structure_list_the_same_services():
    assert set(_catalogue_names()) == set(SERVICE_SPECS)


def test_there_are_50_services():
    assert len(SERVICE_SPECS) == 50


def test_structure_departments_match_the_catalogue():
    assert {d["department"] for d in CATALOGUE_STRUCTURE} == set(CATALOGUE)


def test_each_service_sits_in_the_department_that_lists_it():
    for (_a, _t, _r, services), dept in zip(
        CATALOGUE.values(), CATALOGUE, strict=True
    ):
        for name in services:
            assert SERVICE_SPECS[name]["department"] == dept


def test_retired_services_are_not_in_the_catalogue():
    assert not set(RETIRED_SERVICES) & set(_catalogue_names())


def test_every_service_has_six_unique_titles():
    for spec in _specs():
        titles = spec["titles"]
        assert len(titles) == 6, f"{spec['name']}: {len(titles)} titles"
        assert len(set(titles)) == 6, f"{spec['name']}: duplicate titles"


def test_a_subcategory_never_has_more_than_six_services():
    for dept in CATALOGUE_STRUCTURE:
        names = [sub["name"] for sub in dept["subcategories"]]
        assert len(names) == len(set(names)), dept["department"]
        for sub in dept["subcategories"]:
            assert 1 <= len(sub["services"]) <= 6, sub["name"]


def test_questions_are_valid_for_the_form_validator():
    for spec in _specs():
        keys = [field["key"] for field in spec["fields"]]
        assert keys, f"{spec['name']}: no questions"
        assert len(keys) == len(set(keys)), f"{spec['name']}: repeated key"
        for field in spec["fields"]:
            where = f"{spec['name']} / {field['label']}"
            assert field["key"] and field["label"], where
            assert field["key"] not in RESERVED_KEYS, where
            assert field["type"] in ALLOWED_TYPES, where
            assert field["type"] not in BOOLEAN_TYPES, where
            if field["type"] in SELECT_TYPES | MULTI_SELECT_TYPES:
                assert len(field["options"]) >= 2, where


def test_service_details_refer_to_known_services():
    assert set(SERVICE_DETAILS) <= set(_catalogue_names())


# --- The seed ------------------------------------------------------------


@pytest.mark.django_db
def test_seed_builds_the_catalogue_and_can_be_run_again():
    call_command("seed_service_catalogue")
    call_command("seed_service_catalogue")

    services = Service.objects.filter(name__in=SERVICE_SPECS)
    assert services.count() == 50
    for service in services:
        spec = SERVICE_SPECS[service.name]
        assert service.service_subcategory.name == spec["subcategory"]
        assert (
            service.service_subcategory.service_category_id
            == service.category_id
        )
        assert service.form_fields == spec["fields"]
        titles = ServiceTitleOption.objects.filter(
            service=service, is_active=True
        ).values_list("title", flat=True)
        assert sorted(titles) == sorted(spec["titles"])

    expected = sum(len(d["subcategories"]) for d in CATALOGUE_STRUCTURE)
    assert ServiceSubcategory.objects.count() == expected


@pytest.mark.django_db
def test_every_service_category_knows_its_department():
    call_command("seed_service_catalogue")
    for category in ServiceCategory.objects.filter(name__in=CATALOGUE):
        assert category.department.name == category.name


@pytest.mark.django_db
def test_seed_keeps_questions_an_admin_has_edited():
    call_command("seed_service_catalogue")
    service = Service.objects.get(name="Reviews")
    service.form_fields = [{"key": "custom", "label": "Custom", "type": "text"}]
    service.save()
    call_command("seed_service_catalogue")
    service.refresh_from_db()
    assert service.form_fields[0]["key"] == "custom"


@pytest.mark.django_db
def test_restructure_moves_hides_and_retires_without_duplicates():
    call_command("seed_service_catalogue")

    # Put the database back in its old state.
    camera = Service.objects.get(name="Camera previews")
    ict = Department.objects.get(name="ICT")
    camera.department = ict
    camera.category = ServiceCategory.objects.get(name="ICT")
    camera.service_subcategory = None
    camera.approval_person = "Line Manager / Head of Department"
    camera.fulfilment_target = "2–5 business days"
    camera.save()
    ServiceTitleOption.objects.create(
        service=camera, title="An old camera title", sort_order=9
    )
    retired = Service.objects.create(
        department=Department.objects.get(name="Student Affairs"),
        name="Hostel / room swap request",
        description="old",
        approval_person="x",
        fulfilment_target="x",
        is_active=True,
    )

    # A normal run never moves or hides anything, and never duplicates.
    call_command("seed_service_catalogue")
    camera.refresh_from_db()
    assert camera.department == ict
    assert Service.objects.filter(name="Camera previews").count() == 1
    retired.refresh_from_db()
    assert retired.is_active

    call_command("seed_service_catalogue", restructure=True)
    call_command("seed_service_catalogue", restructure=True)

    assert Service.objects.filter(name="Camera previews").count() == 1
    camera.refresh_from_db()
    assert camera.department.name == "Security"
    assert camera.category.name == "Security"
    assert camera.service_subcategory.name == "Investigations"
    assert camera.approval_person == "Campus Administrator or Head of Security"
    old = ServiceTitleOption.objects.get(title="An old camera title")
    assert not old.is_active
    retired.refresh_from_db()
    assert not retired.is_active