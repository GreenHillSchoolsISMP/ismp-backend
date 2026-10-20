from django.core.management.base import BaseCommand
from django.db import transaction

from ismp.management.commands.seed_initial_configuration import (
    DEPARTMENT_PRESENTATION,
)
from ismp.models import Category, Department, Service, ServiceCategory

# department -> (approval, target, requirements, [services])
CATALOGUE = {
    "ICT": (
        "Line Manager / Head of Department",
        "2–5 business days",
        "48 hours' notice for event setups.",
        [
            "New staff hardware provisioning",
            "Software license / installation request",
            "Shared folder / system access permission",
            "Classroom A/V setup for an upcoming event",
        ],
    ),
    "Facilities Management": (
        "Campus Operations Lead / Facilities Manager",
        "3–7 business days",
        "Minimum 3 days advance notice for events.",
        [
            "Event furniture arrangement (hall setup, extra chairs)",
            "Office or classroom painting / refurbishment",
            "Room signage / notice board installation",
            "Additional office furniture allocation",
        ],
    ),
    "Security": (
        "Campus Administrator or Head of Security",
        "24–48 hours",
        "",
        [
            "Access management: visitor clearance pass, contractor badge provisioning, parking decal issuance",
            "Event security detail reservation (date, location, amount of security)",
            "Extended campus access outside normal hours",
            "Public relation and customer care communication",
        ],
    ),
    "Transport": (
        "School Principal / Transport Coordinator",
        "3–5 business days",
        "Advance notice required.",
        [
            "School bus booking for field trip or sport fixture",
            "Special staff transit/ transfer",
            "Route adjustment for temporary student pickup",
        ],
    ),
    "Student Affairs": (
        "Dean of Students / Boarding Master",
        "2–4 business days",
        "",
        [
            "New student locker allocation",
            "Student ID card replacement",
            "Hostel / room swap request",
            "Student club event space booking",
        ],
    ),
    "Administration": (
        "Campus Admin / Operations Lead",
        "1–3 business days",
        "",
        [
            "Business card / ID printing",
            "Stationery and printer paper bulk order",
            "Executive boardroom reservation & catering setup",
            "Official school stamp / document notarization",
        ],
    ),
    "HR": (
        "HR Business Partner",
        "3–5 business days",
        "",
        [
            "Employment / salary confirmation letter",
            "Leave application adjustments",
            "Medical insurance dependant addition",
            "Staff loan / salary advance documentation",
            "Letters of undertaking",
            "Reviews",
        ],
    ),
    "Marketing & Communication": (
        "Head of Marketing",
        "5–7 business days",
        "",
        [
            "Graphic design for school events (posters, banners)",
            "Campus photographer / videographer booking",
            "Parent newsletter announcement blast",
            "Website/social media content updates",
        ],
    ),
    "Boarding & Pastoral": (
        "Boarding Master / Head Matron",
        "2 business days",
        "",
        [
            "Boarding room swap request",
            "Boarder weekend leave / exeat pass authorisation",
            "Special dietary notice to boarding kitchen",
            "Boarding storage locker assignment",
        ],
    ),
}

# Requirements apply to individual services, not whole departments.
SERVICE_REQUIREMENTS = {
    "Classroom A/V setup for an upcoming event": "48 hours' notice for event setups.",
    "Event furniture arrangement (hall setup, extra chairs)": "Minimum 3 days advance notice for events.",
    "School bus booking for field trip or sport fixture": "Advance notice required.",
    "Special staff transit/ transfer": "Advance notice required.",
    "Route adjustment for temporary student pickup": "Advance notice required.",
}

class Command(BaseCommand):
    help = "Create departments, link incident categories, seed services."

    @transaction.atomic
    def handle(self, *args, **options):
        new_services = 0
        for dept_name, (approver, target, reqs, services) in CATALOGUE.items():
            department, _ = Department.objects.update_or_create(
                name=dept_name,
                defaults={
                    "description": "",
                    **DEPARTMENT_PRESENTATION.get(dept_name, {}),
                },
            )

            # Link the global incident category with the same name.
            Category.objects.filter(
                name=dept_name, department__isnull=True
            ).update(department=department)

            svc_cat, _ = ServiceCategory.objects.get_or_create(name=dept_name)

            for name in services:
                _, created = Service.objects.update_or_create(
                    department=department,
                    name=name,
                    defaults={
                        "description": name,
                        "category": svc_cat,
                        "approval_person": approver,
                        "fulfilment_target": target,
                        "requirements": SERVICE_REQUIREMENTS.get(name, ""),
                        "is_active": True,
                    },
                )
                new_services += created

        self.stdout.write(
            self.style.SUCCESS(
                f"Done. {new_services} services created, "
                f"{Service.objects.count()} total."
            )
        )