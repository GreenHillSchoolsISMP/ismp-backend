"""Checks on the service catalogue structure and the seed that loads it.

Replaces test_service_title_defaults.py.
"""

import pytest
from django.core.management import call_command

from ismp.management.commands.seed_service_catalogue import (
    CATALOGUE,
    OLD_SUBCATEGORIES,
    SERVICE_DETAILS,
    SERVICE_SPECS,
    SUBCATEGORY_MOVES,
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


def test_there_are_379_services():
    # 50 were already live and 329 were added across the eleven departments.
    assert len(SERVICE_SPECS) == 379


def test_each_department_has_the_services_the_draft_approved():
    sizes = {
        dept: len(services)
        for dept, (_a, _t, _r, services) in CATALOGUE.items()
    }
    assert sizes == {
        "ICT": 41,
        "Facilities Management": 64,
        "Security": 28,
        "Transport": 25,
        "Student Affairs": 32,
        "Administration": 30,
        "HR": 37,
        "Marketing & Communication": 36,
        "Boarding & Pastoral": 26,
        "Sickbay (Infirmary)": 31,
        "Kitchen & Catering": 29,
    }


def test_no_service_asks_a_student_or_parent_to_consent():
    """Only signed-in staff request services, so no form asks for consent."""
    for spec in _specs():
        for field in spec["fields"]:
            label = field["label"].lower()
            assert "has agreed" not in label, f"{spec['name']}: {field['label']}"
            assert "consent" not in label, f"{spec['name']}: {field['label']}"


def test_moves_point_at_real_subcategories():
    for name, (old, new) in SUBCATEGORY_MOVES.items():
        assert old != new, name
        assert SERVICE_SPECS[name]["subcategory"] == new, name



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
    assert services.count() == len(SERVICE_SPECS)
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
    assert camera.service_subcategory.name == "Cameras & Footage"
    assert camera.approval_person == "Campus Administrator or Head of Security"
    old = ServiceTitleOption.objects.get(title="An old camera title")
    assert not old.is_active
    retired.refresh_from_db()
    assert not retired.is_active


@pytest.mark.django_db
def test_restructure_moves_existing_services_into_their_new_subcategory():
    call_command("seed_service_catalogue")
    # Put one existing service back where it used to be.
    service = Service.objects.get(name="Classroom A/V setup for an upcoming event")
    old = ServiceSubcategory.objects.create(
        service_category=service.category, name="AV & Events"
    )
    service.service_subcategory = old
    service.save()

    # A normal run leaves it where it is.
    call_command("seed_service_catalogue")
    service.refresh_from_db()
    assert service.service_subcategory.name == "AV & Events"

    call_command("seed_service_catalogue", restructure=True)
    call_command("seed_service_catalogue", restructure=True)
    service.refresh_from_db()
    assert service.service_subcategory.name == "Classrooms, Labs & Events"
    # The old subcategory is empty now, so it is removed.
    assert not ServiceSubcategory.objects.filter(
        service_category=service.category, name="AV & Events"
    ).exists()


@pytest.mark.django_db
def test_restructure_never_overwrites_a_subcategory_an_admin_chose():
    call_command("seed_service_catalogue")
    service = Service.objects.get(name="Reviews")
    custom = ServiceSubcategory.objects.create(
        service_category=service.category, name="Our own group"
    )
    service.service_subcategory = custom
    service.save()

    call_command("seed_service_catalogue", restructure=True)
    service.refresh_from_db()
    assert service.service_subcategory.name == "Our own group"


@pytest.mark.django_db
def test_an_old_subcategory_still_in_use_is_kept():
    call_command("seed_service_catalogue")
    service = Service.objects.get(name="Reviews")
    old = ServiceSubcategory.objects.create(
        service_category=service.category, name="Pay & Performance"
    )
    other = Service.objects.create(
        department=service.department,
        category=service.category,
        service_subcategory=old,
        name="A service an admin added",
        description="x",
        approval_person="x",
        fulfilment_target="x",
    )
    service.service_subcategory = old
    service.save()

    call_command("seed_service_catalogue", restructure=True)
    assert ServiceSubcategory.objects.filter(pk=old.pk).exists()
    other.refresh_from_db()
    assert other.service_subcategory_id == old.pk


def test_old_subcategories_are_the_ones_the_structure_dropped():
    assert ("ICT", "AV & Events") in OLD_SUBCATEGORIES
    assert ("Boarding & Pastoral", "Accommodation") not in OLD_SUBCATEGORIES
    assert ("Sickbay (Infirmary)", "Health Checks & Letters") in OLD_SUBCATEGORIES
