
from django.db import migrations


CATEGORY_GROUPS = {
    "ICT": [
        "Network & Connectivity",
        "Classroom Technology",
        "Hardware & Devices",
        "Accounts & Software",
    ],
    "Facilities": [
        "Utilities",
        "Health & Safety",
        "Maintenance & Repairs",
        "Appearance & Improvements",
    ],
    "Security": [
        "Safety & Emergencies",
        "Access Control",
        "Parking & Traffic",
    ],
    "Transport": [
        "Transport Operations",
        "Fleet Maintenance",
        "Routes & Scheduling",
    ],
    "Student Affairs": [
        "Health & Emergencies",
        "Discipline & Conduct",
        "Student Support",
    ],
    "Administration": [
        "Academic Operations",
        "Meetings & Events",
        "Records & Documentation",
        "Office Supplies",
    ],
    "HR": [
        "Payroll & Contracts",
        "Workplace Safety",
        "Recruitment & Onboarding",
        "Employee Relations",
        "HR Records & Support",
    ],
    "Marketing & Communication": [
        "Brand & Public Relations",
        "Parent Communications",
        "Digital Platforms",
    ],
    "Boarding & Pastoral": [
        "Residential Safety & Facilities",
        "Pastoral Care",
        "Boarder Welfare",
    ],
}


def restructure_categories(apps, schema_editor):
    Category = apps.get_model("ismp", "Category")
    Subcategory = apps.get_model("ismp", "Subcategory")
    IncidentSubcategory = apps.get_model("ismp", "IncidentSubcategory")

    database = schema_editor.connection.alias

    category_count = Category.objects.using(database).count()
    subcategory_count = Subcategory.objects.using(database).count()
    grouping_count = IncidentSubcategory.objects.using(database).count()

    # A fresh database may not have the legacy data to restructure.
    if (
        category_count == 0
        and subcategory_count == 0
        and grouping_count == 0
    ):
        return

    # Preserve safety checks whenever existing data is present.
    if category_count != 32:
        raise RuntimeError(
            "Expected exactly 32 existing categories before restructuring."
        )

    if subcategory_count != 36:
        raise RuntimeError(
            "Expected exactly 36 detailed subcategories before restructuring."
        )

    if grouping_count != 0:
        raise RuntimeError(
            "Incident grouping records already exist; refusing to duplicate them."
        )

    old_categories = {
        category.name: category
        for category in Category.objects.using(database).all()
    }

    expected_groups = {
        group
        for groups in CATEGORY_GROUPS.values()
        for group in groups
    }

    if set(old_categories) != expected_groups:
        missing = sorted(expected_groups - set(old_categories))
        unexpected = sorted(set(old_categories) - expected_groups)

        raise RuntimeError(
            "Category names do not match the approved mapping. "
            f"Missing: {missing}; unexpected: {unexpected}"
        )

    # Create the nine global parent categories.
    parent_categories = {}

    for parent_name in CATEGORY_GROUPS:
        parent, created = Category.objects.using(database).get_or_create(
            name=parent_name,
            department=None,
            defaults={"description": ""},
        )

        if not created:
            raise RuntimeError(
                f"Parent category {parent_name!r} already exists; "
                "refusing to continue."
            )

        parent_categories[parent_name] = parent

    # Create the 32 grouping records and connect existing details.
    for parent_name, group_names in CATEGORY_GROUPS.items():
        parent = parent_categories[parent_name]

        for group_name in group_names:
            old_group = old_categories[group_name]

            grouping = IncidentSubcategory.objects.using(database).create(
                category=parent,
                name=old_group.name,
                description=old_group.description,
            )

            details = Subcategory.objects.using(database).filter(
                category_id=old_group.pk
            )

            for detail in details:
                detail.incident_subcategory = grouping
                detail.category = parent
                detail.save(
                    using=database,
                    update_fields=[
                        "incident_subcategory",
                        "category",
                    ],
                )


def reverse_restructure_categories(apps, schema_editor):
    raise RuntimeError(
        "This data migration cannot be reversed automatically. "
        "Restore the database backup if rollback is required."
    )


class Migration(migrations.Migration):
    dependencies = [
        ("ismp", "0022_subcategory_incident_subcategory"),
    ]

    operations = [
        migrations.RunPython(
            restructure_categories,
            reverse_restructure_categories,
        ),
    ]
