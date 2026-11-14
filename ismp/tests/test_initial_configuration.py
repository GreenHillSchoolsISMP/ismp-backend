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
        "Sickbay (Infirmary)",
        "Kitchen & Catering",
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
        "Campus Outage",
        "Classroom Tech Failure",
        "Individual Hardware",
        "Access to school systems",
        "Camera system",
        "Executive Meeting Logistics",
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
            "Campus Outage": ("P1", "2–4 hours"),
            "Classroom Tech Failure": ("P2", "4–8 hours"),
            "Individual Hardware": ("P3", "24 hours"),
            "Access to school systems": ("P1", "2–4 hours"),
            "Camera system": ("P3", "24 hours"),
            "Executive Meeting Logistics": ("P2", "4 hours"),
        },
        "Facilities Management": {
            "Critical Utility Breakdown": ("P1", "2–4 hours"),
            "Health & Structural Hazard": ("P2", "6–8 hours"),
            "Routine Maintenance/Repair": ("P3", "24–48 hours"),
            "Minor Aesthetic Requests": ("P4", "3–5 days"),
            "Venue bookings": ("P3", "24–48 hours"),
        },
        "Security": {
            "Active Safety Breach": ("P1", "Immediate (< 1 hour)"),
            "Electronic Access Failure": ("P2", "2–4 hours"),
            "Parking Management": ("P2", "2–4 hours"),
            "Crime Scene Management": ("P2", "8 working hours"),
        },
        "Transport": {
            "Active Transit Breakdown": ("P1", "Immediate (< 1 hour)"),
            "Scheduled Run Unavailability": ("P2", "2–4 hours"),
            "Fleet Maintenance/Repair": ("P3", "2–3 days"),
            "Route & Schedule Changes": ("P4", "3–5 days"),
        },
        "Student Affairs": {
            "Student Health/Crisis": ("P1", "Immediate (< 1 hour)"),
            "Disciplinary & Behaviour Case": ("P3", "24–48 hours"),
            "Welfare Inquiries & Requests": ("P4", "3–5 days"),
        },
        "Administration": {
            "Core Exam/Academic Blocker": ("P1", "2–4 hours"),
            "Executive Meeting Logistics": ("P2", "4 hours"),
            "Document Processing & Records": ("P3", "24–48 hours"),
            "General Office Supplies": ("P4", "3–5 days"),
        },
        "HR": {
            "Payroll/Contract Blocker": ("P1", "2–4 hours"),
            "Physical altercation": ("P1", "2–4 hours"),
            "Accidents (on/off campus)": ("P1", "2–4 hours"),
            "Onboarding/Covering": ("P4", "8 hours"),
            "Staff Disciplinary/Grievance/Lack of compliance": (
                "P3",
                "3–5 days",
            ),
            "Routine Inquiries & Records": ("P4", "5 days"),
        },
        "Marketing & Communication": {
            "Severe Brand/PR Emergency": ("P1", "1–2 hours"),
            "Escalated Parent Relations": ("P2", "4–8 hours"),
            "Digital Platform Outage": ("P2", "4 hours"),
            "Routine Communications Incident": ("P3", "1 business day"),
            "Low-Risk Content or Information Issue": ("P4", "3 business days"),
        },
        "Boarding & Pastoral": {
            "Residential Emergency": ("P1", "Immediate (< 30 min)"),
            "Living Condition Failure": ("P1", "2–4 hours"),
            "Pastoral & Matron Care Issue": ("P2", "8–12 hours"),
            "Boarder Welfare/Conflict": ("P3", "24–48 hours"),
        },
        "Sickbay (Infirmary)": {
            "Acute Medical Crisis": ("P1", "Immediate (< 30 min)"),
            "Infectious Outbreak": ("P1", "Immediate (< 30 min)"),
            "Emergency Coordination": ("P1", "Immediate (< 30 min)"),
            "Emergency Supply/Equipment Failure": ("P2", "1–2 hours"),
            "Referrals & Isolation": ("P2", "1–2 hours"),
            "Routine Minor Injuries & Ailments": ("P3", "4–8 hours"),
            "Medical Records & Equipment Checks": ("P4", "24 hours"),
        },
        "Kitchen & Catering": {
            "Food Safety & Hazards": ("P1", "Immediate (< 1 hour)"),
            "Storage & Infrastructure Failure": ("P1", "Immediate (< 1 hour)"),
            "Safety Emergencies": ("P1", "Immediate (< 1 hour)"),
            "Prep Equipment Failure": ("P2", "2–4 hours"),
            "Utilities & Hygiene": ("P2", "2–4 hours"),
            "Sanitation": ("P2", "2–4 hours"),
            "Meal Service Disruption": ("P3", "4–8 hours"),
            "Dining Hall Upkeep": ("P4", "24–48 hours"),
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
        name="Internet or network down across campus",
        priority="P1",
        sla="2–4 hours",
    )

    call_command("seed_initial_configuration")

    old_row.refresh_from_db()
    assert old_row.name == "Campus Outage"
    assert (old_row.priority, old_row.sla) == ("P1", "2–4 hours")
    assert not Subcategory.objects.filter(
        name="Internet or network down across campus"
    ).exists()
    assert Subcategory.objects.filter(category__department=ict).count() == 6

    # A second run changes nothing.
    call_command("seed_initial_configuration")
    assert Subcategory.objects.filter(category__department=ict).count() == 6