
from django.db import migrations


# Original category IDs are recorded so the migration can be reversed.
LEGACY_CATEGORY_IDS = {
    "ICT": 41,
    "Hardware & Equipment": 42,
    "Software & Licensing": 43,
    "Access & Permissions": 44,
    "Events & A/V": 45,
    "Events & Furniture": 46,
    "Maintenance & Refurbishment": 47,
    "Signage": 48,
    "Office Furniture": 49,
    "Access Management": 50,
    "Event Security": 51,
    "Extended Access": 52,
    "Communication & Customer Care": 53,
    "Transport Booking": 54,
    "Staff Transit": 55,
    "Route Changes": 56,
    "Student Facilities": 57,
    "Student Identification": 58,
    "Accommodation": 59,
    "Student Activities": 60,
    "Printing & Stationery": 61,
    "Meetings & Catering": 62,
    "Official Documents": 63,
    "Employment Documents": 64,
    "Leave Administration": 65,
    "Benefits": 66,
    "Staff Financial Documentation": 67,
    "Reviews": 68,
    "Graphic Design": 69,
    "Photography & Videography": 70,
    "Parent Communications": 71,
    "Digital Content": 72,
    "Leave Authorisation": 73,
    "Dietary Notices": 74,
    "Storage": 75,
}


PARENT_BY_SUBCATEGORY = {
    "Hardware & Equipment": "ICT",
    "Software & Licensing": "ICT",
    "Access & Permissions": "ICT",
    "Access Management": "ICT",
    "Events & A/V": "ICT",
    "Events & Furniture": "Facilities",
    "Maintenance & Refurbishment": "Facilities",
    "Office Furniture": "Facilities",
    "Signage": "Facilities",
    "Event Security": "Security",
    "Extended Access": "Security",
    "Transport Booking": "Transport",
    "Route Changes": "Transport",
    "Staff Transit": "Transport",
    "Student Facilities": "Student Affairs",
    "Student Identification": "Student Affairs",
    "Student Activities": "Student Affairs",
    "Meetings & Catering": "Administration",
    "Printing & Stationery": "Administration",
    "Official Documents": "Administration",
    "Employment Documents": "HR",
    "Benefits": "HR",
    "Leave Administration": "HR",
    "Staff Financial Documentation": "HR",
    "Reviews": "HR",
    "Communication & Customer Care": "Marketing & Communication",
    "Graphic Design": "Marketing & Communication",
    "Parent Communications": "Marketing & Communication",
    "Photography & Videography": "Marketing & Communication",
    "Digital Content": "Marketing & Communication",
    "Accommodation": "Boarding & Pastoral",
    "Dietary Notices": "Boarding & Pastoral",
    "Storage": "Boarding & Pastoral",
    "Leave Authorisation": "Boarding & Pastoral",
}


PARENT_CATEGORIES = (
    "ICT",
    "Facilities",
    "Security",
    "Transport",
    "Student Affairs",
    "Administration",
    "HR",
    "Marketing & Communication",
    "Boarding & Pastoral",
)


def restructure_service_catalogue(apps, schema_editor):
    ServiceCategory = apps.get_model("ismp", "ServiceCategory")
    ServiceSubcategory = apps.get_model("ismp", "ServiceSubcategory")
    Service = apps.get_model("ismp", "Service")

    database = schema_editor.connection.alias

    category_count = ServiceCategory.objects.using(database).count()
    subcategory_count = ServiceSubcategory.objects.using(database).count()
    service_count = Service.objects.using(database).count()

    # Fresh test databases may have no legacy catalogue data.
    if (
        category_count == 0
        and subcategory_count == 0
        and service_count == 0
    ):
        return

    categories = {
        category.name: category
        for category in ServiceCategory.objects.using(database).all()
    }

    # Check the starting data before changing anything.
    if set(categories) != set(LEGACY_CATEGORY_IDS):
        raise RuntimeError(
            "Service category names do not match the expected starting data."
        )

    if len(categories) != 35:
        raise RuntimeError("Expected exactly 35 legacy service categories.")

    for name, expected_id in LEGACY_CATEGORY_IDS.items():
        if categories[name].pk != expected_id:
            raise RuntimeError(
                f"Unexpected ID for service category {name!r}: "
                f"expected {expected_id}, found {categories[name].pk}."
            )

    if service_count != 37:
        raise RuntimeError(
            "Expected exactly 37 services; refusing to restructure."
        )

    if subcategory_count != 0:
        raise RuntimeError(
            "Service subcategories already exist; refusing to duplicate them."
        )

    # Reuse ICT and create the other eight main categories.
    parents = {"ICT": categories["ICT"]}

    for name in PARENT_CATEGORIES:
        if name == "ICT":
            continue

        parents[name] = ServiceCategory.objects.using(database).create(
            name=name,
            description="",
        )

    # Copy each legacy category into its new subcategory.
    subcategories = {}

    for subcategory_name, parent_name in PARENT_BY_SUBCATEGORY.items():
        old_category = categories[subcategory_name]

        subcategories[subcategory_name] = (
            ServiceSubcategory.objects.using(database).create(
                category=None,
                service_category=parents[parent_name],
                name=old_category.name,
                description=old_category.description,
                priority="",
                sla="",
            )
        )

    # Move services to their new parent and subcategory.
    for service in Service.objects.using(database).all():
        old_category = next(
            (
                name
                for name, category in categories.items()
                if category.pk == service.category_id
            ),
            None,
        )

        if old_category not in PARENT_BY_SUBCATEGORY:
            raise RuntimeError(
                f"Service {service.pk} references an unexpected category."
            )

        parent_name = PARENT_BY_SUBCATEGORY[old_category]
        service.category_id = parents[parent_name].pk
        service.service_subcategory_id = subcategories[old_category].pk
        service.save(
            using=database,
            update_fields=["category", "service_subcategory"],
        )

    # Remove the old child categories after moving their services.
    for name in PARENT_BY_SUBCATEGORY:
        categories[name].delete(using=database)


def reverse_service_catalogue_restructure(apps, schema_editor):
    ServiceCategory = apps.get_model("ismp", "ServiceCategory")
    ServiceSubcategory = apps.get_model("ismp", "ServiceSubcategory")
    Service = apps.get_model("ismp", "Service")

    database = schema_editor.connection.alias

    category_count = ServiceCategory.objects.using(database).count()
    subcategory_count = ServiceSubcategory.objects.using(database).count()
    service_count = Service.objects.using(database).count()

    # Nothing needs reversing if the migration was skipped on an empty DB.
    if (
        category_count == 0
        and subcategory_count == 0
        and service_count == 0
    ):
        return

    subcategories = {
        subcategory.name: subcategory
        for subcategory in ServiceSubcategory.objects.using(database).filter(
            service_category__name__in=PARENT_CATEGORIES
        )
    }

    if set(subcategories) != set(PARENT_BY_SUBCATEGORY):
        raise RuntimeError(
            "Cannot reverse safely: service subcategories have changed."
        )

    if service_count != 37:
        raise RuntimeError(
            "Cannot reverse safely: the service count has changed."
        )

    # Recreate the original categories using their original IDs.
    for name, category_id in LEGACY_CATEGORY_IDS.items():
        if name == "ICT":
            continue

        ServiceCategory.objects.using(database).create(
            pk=category_id,
            name=name,
            description=subcategories[name].description,
        )

    # Restore each service's original category relationship.
    for service in Service.objects.using(database).all():
        subcategory = (
            subcategories.get(service.service_subcategory.name)
            if service.service_subcategory_id
            else None
        )

        if subcategory is None or subcategory.name not in LEGACY_CATEGORY_IDS:
            raise RuntimeError(
                f"Cannot restore the original category for service {service.pk}."
            )

        service.category_id = LEGACY_CATEGORY_IDS[subcategory.name]
        service.service_subcategory_id = None
        service.save(
            using=database,
            update_fields=["category", "service_subcategory"],
        )

    # Remove only the subcategories created by this migration.
    ServiceSubcategory.objects.using(database).filter(
        pk__in=[subcategory.pk for subcategory in subcategories.values()]
    ).delete()

    # ICT existed before this migration, so leave it in place.
    ServiceCategory.objects.using(database).filter(
        name__in=[
            name for name in PARENT_CATEGORIES if name != "ICT"
        ]
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ismp", "0023_restructure_incident_categories"),
    ]

    operations = [
        migrations.RunPython(
            restructure_service_catalogue,
            reverse_service_catalogue_restructure,
        ),
    ]
