import pytest
from django.core.management import call_command

from ismp.models import Campus, Category, Department, Subcategory


@pytest.fixture
def seeded_configuration():
    call_command("seed_initial_configuration")


@pytest.mark.django_db
def test_initial_incident_departments_exist(seeded_configuration):
    expected_departments = {
        "ICT",
        "Facilities Management",
        "Security",
        "Transport",
        "Student Affairs",
        "Administration",
        "HR",
        "Marketing & Communication",
        "Boarding & Pastoral",
    }

    actual_departments = set(
        Department.objects.values_list("name", flat=True)
    )

    assert actual_departments == expected_departments

    # Every department should have at least one category.
    for department in Department.objects.all():
        assert department.categories.exists()


@pytest.mark.django_db
def test_ict_has_initial_subcategories(seeded_configuration):
    ict = Department.objects.get(name="ICT")

    expected_subcategories = {
        "Internet or network down across campus",
        "Projector, screen or classroom device not working",
        "My laptop, computer or printer has a problem",
        "I need an account, access or software",
    }

    actual_subcategories = set(
        Subcategory.objects.filter(
            category__department=ict
        ).values_list("name", flat=True)
    )

    assert actual_subcategories == expected_subcategories


@pytest.mark.django_db
def test_initial_subcategories_have_correct_priority_and_sla(
    seeded_configuration,
):
    expected_configuration = {
        "ICT": {
            "Internet or network down across campus": ("P1", "2–4 hours"),
            "Projector, screen or classroom device not working": (
                "P2",
                "4–8 hours",
            ),
            "My laptop, computer or printer has a problem": (
                "P3",
                "24 hours",
            ),
            "I need an account, access or software": ("P4", "48 hours"),
        },
        "Facilities Management": {
            "No power, water or other essential service": ("P1", "2–4 hours"),
            "Unsafe building or health hazard": ("P2", "6–8 hours"),
            "Something needs fixing": ("P3", "24–48 hours"),
            "Painting, decor or small improvements": ("P4", "3–5 days"),
        },
        "Security": {
            "Emergency: someone is in danger or has broken in": (
                "P1",
                "Immediate (< 1 hour)",
            ),
            "Door, gate or access card not working": ("P2", "2–4 hours"),
            "Parking problem": ("P2", "2–4 hours"),
            "Theft or crime to report": ("P3", "24 hours"),
        },
        "Transport": {
            "Bus has broken down on the road": (
                "P1",
                "Immediate (< 1 hour)",
            ),
            "Bus did not turn up for a planned trip": ("P2", "2–4 hours"),
            "Bus needs repair or servicing": ("P3", "2–3 days"),
            "Request to change a route or timetable": ("P4", "3–5 days"),
        },
        "Student Affairs": {
            "Student is sick, hurt or in crisis": (
                "P1",
                "Immediate (< 1 hour)",
            ),
            "Student behaviour or discipline concern": (
                "P3",
                "24–48 hours",
            ),
            "Student support question or request": ("P4", "3–5 days"),
        },
        "Administration": {
            "Problem stopping exams or lessons": ("P1", "2–4 hours"),
            "Set up a leadership meeting": ("P2", "4 hours"),
            "Documents, letters or records request": ("P3", "24–48 hours"),
            "Request for office supplies": ("P4", "3–5 days"),
        },
        "HR": {
            "Salary or contract problem": ("P1", "2–4 hours"),
            "Fight or physical conflict between staff": ("P1", "2–4 hours"),
            "Accident or injury (at school or away)": ("P1", "2–4 hours"),
            "New staff setup or cover for absent staff": ("P4", "8 hours"),
            "Staff complaint or rule-breaking": ("P3", "3–5 days"),
            "General HR question or record request": ("P4", "5 days"),
        },
        "Marketing & Communication": {
            "Serious issue harming the school's image": ("P1", "1–2 hours"),
            "Upset parent needs urgent attention": ("P2", "4–8 hours"),
            "Website or social media not working": ("P2", "4 hours"),
        },
        "Boarding & Pastoral": {
            "Emergency in the dormitory": ("P1", "Immediate (< 30 min)"),
            "Dormitory not livable (water, power, beds)": (
                "P1",
                "2–4 hours",
            ),
            "Matron or care concern": ("P2", "8–12 hours"),
            "Boarder wellbeing or conflict": ("P3", "24–48 hours"),
        },
    }

    for department_name, subcategories in expected_configuration.items():
        department = Department.objects.get(name=department_name)

        for subcategory_name, expected_values in subcategories.items():
            subcategory = Subcategory.objects.get(
                category__department=department,
                name=subcategory_name,
            )

            assert (
                subcategory.priority,
                subcategory.sla,
            ) == expected_values


@pytest.mark.django_db
def test_seed_command_is_idempotent(seeded_configuration):
    initial_department_count = Department.objects.count()
    initial_category_count = Category.objects.count()
    initial_subcategory_count = Subcategory.objects.count()

    call_command("seed_initial_configuration")

    assert Department.objects.count() == initial_department_count
    assert Category.objects.count() == initial_category_count
    assert Subcategory.objects.count() == initial_subcategory_count


@pytest.mark.django_db
def test_initial_campuses_exist():
    call_command("seed_initial_configuration")

    expected_campuses = {
        "Greenhill Kibuli",
        "Greenhill International",
        "Greenhill Buwaate",
    }

    actual_campuses = set(
        Campus.objects.values_list("name", flat=True)
    )

    assert actual_campuses == expected_campuses


@pytest.mark.django_db
def test_old_subcategory_names_are_renamed_in_place():
    ict = Department.objects.create(name="ICT")
    parent = Category.objects.create(department=ict, name="ICT")
    old_row = Subcategory.objects.create(
        category=parent,
        name="Campus Outage",
        priority="P1",
        sla="2–4 hours",
    )

    call_command("seed_initial_configuration")

    old_row.refresh_from_db()
    assert old_row.name == "Internet or network down across campus"
    assert (old_row.priority, old_row.sla) == ("P1", "2–4 hours")
    assert not Subcategory.objects.filter(name="Campus Outage").exists()
    assert Subcategory.objects.filter(category__department=ict).count() == 4

    # A second run changes nothing.
    call_command("seed_initial_configuration")
    assert Subcategory.objects.filter(category__department=ict).count() == 4