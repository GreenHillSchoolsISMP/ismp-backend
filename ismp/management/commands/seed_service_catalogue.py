from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ismp.models import Department, ServiceCategory, Service


# Categories and services are derived from the GreenHill
# service catalogue supplied for this project.
#
# Each service entry contains:
# (service name, category, requirements)
#
# Descriptions initially use the supplied service name.
# Requirements remain blank unless advance notice was specified.

SERVICE_CATALOGUE = {
    "ICT": {
        "approval": "Line Manager / Head of Department",
        "target": "2–5 business days",
        "services": [
            ("New staff hardware provisioning", "Hardware & Equipment", ""),
            ("Software license / installation request", "Software & Licensing", ""),
            ("Shared folder / system access permission", "Access & Permissions", ""),
            (
                "Classroom A/V setup for an upcoming event",
                "Events & A/V",
                "48 hours' notice for event setups.",
            ),
        ],
    },
    "Facilities Management": {
        "approval": "Campus Operations Lead / Facilities Manager",
        "target": "3–7 business days",
        "services": [
            (
                "Event furniture arrangement (hall setup, extra chairs)",
                "Events & Furniture",
                "Minimum 3 days advance notice for events.",
            ),
            (
                "Office or classroom painting / refurbishment",
                "Maintenance & Refurbishment",
                "",
            ),
            (
                "Room signage / notice board installation",
                "Signage",
                "",
            ),
            (
                "Additional office furniture allocation",
                "Office Furniture",
                "",
            ),
        ],
    },
    "Security": {
        "approval": "Campus Administrator or Head of Security",
        "target": "24–48 hours",
        "services": [
            (
                "Access management: visitor clearance pass, contractor badge provisioning, parking decal issuance",
                "Access Management",
                "",
            ),
            (
                "Event security detail reservation (date, location, amount of security)",
                "Event Security",
                "",
            ),
            (
                "Extended campus access outside normal hours",
                "Extended Access",
                "",
            ),
            (
                "Public relation and customer care communication",
                "Communication & Customer Care",
                "",
            ),
        ],
    },
    "Transport": {
        "approval": "School Principal / Transport Coordinator",
        "target": "3–5 business days",
        "services": [
            (
                "School bus booking for field trip or sport fixture",
                "Transport Booking",
                "Advance notice required.",
            ),
            (
                "Special staff transit/ transfer",
                "Staff Transit",
                "Advance notice required.",
            ),
            (
                "Route adjustment for temporary student pickup",
                "Route Changes",
                "Advance notice required.",
            ),
        ],
    },
    "Student Affairs": {
        "approval": "Dean of Students / Boarding Master",
        "target": "2–4 business days",
        "services": [
            (
                "New student locker allocation",
                "Student Facilities",
                "",
            ),
            (
                "Student ID card replacement",
                "Student Identification",
                "",
            ),
            (
                "Hostel / room swap request",
                "Accommodation",
                "",
            ),
            (
                "Student club event space booking",
                "Student Activities",
                "",
            ),
        ],
    },
    "Administration": {
        "approval": "Campus Admin / Operations Lead",
        "target": "1–3 business days",
        "services": [
            (
                "Business card / ID printing",
                "Printing & Stationery",
                "",
            ),
            (
                "Stationery and printer paper bulk order",
                "Printing & Stationery",
                "",
            ),
            (
                "Executive boardroom reservation & catering setup",
                "Meetings & Catering",
                "",
            ),
            (
                "Official school stamp / document notarization",
                "Official Documents",
                "",
            ),
        ],
    },
    "HR": {
        "approval": "HR Business Partner",
        "target": "3–5 business days",
        "services": [
            (
                "Employment / salary confirmation letter",
                "Employment Documents",
                "",
            ),
            (
                "Leave application adjustments",
                "Leave Administration",
                "",
            ),
            (
                "Medical insurance dependant addition",
                "Benefits",
                "",
            ),
            (
                "Staff loan / salary advance documentation",
                "Staff Financial Documentation",
                "",
            ),
            (
                "Letters of undertaking",
                "Employment Documents",
                "",
            ),
            (
                "Reviews",
                "Reviews",
                "",
            ),
        ],
    },
    "Marketing & Communication": {
        "approval": "Head of Marketing",
        "target": "5–7 business days",
        "services": [
            (
                "Graphic design for school events (posters, banners)",
                "Graphic Design",
                "",
            ),
            (
                "Campus photographer / videographer booking",
                "Photography & Videography",
                "",
            ),
            (
                "Parent newsletter announcement blast",
                "Parent Communications",
                "",
            ),
            (
                "Website/social media content updates",
                "Digital Content",
                "",
            ),
        ],
    },
    "Boarding & Pastoral": {
        "approval": "Boarding Master / Head Matron",
        "target": "2 business days",
        "services": [
            (
                "Boarding room swap request",
                "Accommodation",
                "",
            ),
            (
                "Boarder weekend leave / exeat pass authorisation",
                "Leave Authorisation",
                "",
            ),
            (
                "Special dietary notice to boarding kitchen",
                "Dietary Notices",
                "",
            ),
            (
                "Boarding storage locker assignment",
                "Storage",
                "",
            ),
        ],
    },
}


class Command(BaseCommand):
    help = "Seed the GreenHill service catalogue."

    @transaction.atomic
    def handle(self, *args, **options):
        created_categories = 0
        created_services = 0
        updated_services = 0

        try:
            for department_name, configuration in SERVICE_CATALOGUE.items():
                department = Department.objects.get(name=department_name)

                for service_name, category_name, requirements in (
                    configuration["services"]
                ):
                    category, category_created = (
                        ServiceCategory.objects.update_or_create(
                            name=category_name,
                            defaults={"description": ""},
                        )
                    )

                    if category_created:
                        created_categories += 1

                    _, service_created = Service.objects.update_or_create(
                        department=department,
                        name=service_name,
                        defaults={
                            "description": service_name,
                            "category": category,
                            "approval_person": configuration["approval"],
                            "fulfilment_target": configuration["target"],
                            "requirements": requirements,
                            "eligibility": "",
                        },
                    )

                    if service_created:
                        created_services += 1
                    else:
                        updated_services += 1

        except Department.DoesNotExist as exc:
            raise CommandError(
                f"Required department is missing: {exc}"
            ) from exc

        self.stdout.write(
            self.style.SUCCESS(
                "Service catalogue seeded successfully. "
                f"New categories: {created_categories}; "
                f"new services: {created_services}; "
                f"updated services: {updated_services}."
            )
        )
