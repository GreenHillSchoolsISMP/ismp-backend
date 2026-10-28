"""Seed the content that used to live inside the frontend as dummy data.

Everything here was previously hard-coded in the React app:

* the general "popular" FAQs (`POPULAR_FAQS` in the old `content.ts`),
* the departments highlighted in the "Popular Category" row
  (`POPULAR_SHORT_NAMES` in `IncidentCategories.tsx`),
* the version/build/support/legal facts on the Settings page
  (`APP_VERSION`, `APP_BUILD`, `SUPPORT_EMAIL` and the three legal links),
* the demo user's profile, their signed-in devices and their notifications.

Running this command copies that data into the database so the backend becomes
the single source of truth. The copies in the frontend are left untouched.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from ismp.accounts import ensure_app_info, get_default_user
from ismp.models import Department, GeneralFaq, PopularDepartment

# From the old `content.ts` -> `POPULAR_FAQS`.
GENERAL_FAQS = [
    {
        "question": "How do I report an incident?",
        "answer": (
            "Open Report Incident, choose the department the issue belongs "
            "to, pick the closest subcategory, describe what happened and "
            "submit. You will get a ticket number straight away."
        ),
        "position": 0,
    },
    {
        "question": "How to request a service?",
        "answer": (
            "Open Request Service, choose the department, pick the service "
            "you need, add the details and submit. Requests are scheduled by "
            "the department."
        ),
        "position": 1,
    },
    {
        "question": "What are the security procedures?",
        "answer": (
            "All visitors sign in at the gate and wear a visitor badge. Staff "
            "carry their ID badge at all times and report anything unusual "
            "immediately."
        ),
        "position": 2,
    },
    {
        "question": "How can I check my ticket status?",
        "answer": (
            "Enter your ticket number in the Track Ticket box on the home "
            "page, or open Requests to see everything you have submitted, "
            "with live statuses."
        ),
        "position": 3,
    },
]

# From `POPULAR_SHORT_NAMES` in `IncidentCategories.tsx`.
POPULAR_DEPARTMENTS = [
    "ICT",
    "Facilities Management",
]


class Command(BaseCommand):
    help = (
        "Copy the remaining frontend dummy data (popular FAQs, popular "
        "departments, app/version facts and the demo account) into the "
        "database."
    )

    @transaction.atomic
    def handle(self, *args, **options):
        created_faqs = 0
        for entry in GENERAL_FAQS:
            _, created = GeneralFaq.objects.update_or_create(
                question=entry["question"],
                defaults={
                    "answer": entry["answer"],
                    "position": entry["position"],
                },
            )
            created_faqs += 1 if created else 0

        self.stdout.write(
            f"General FAQs ready: {created_faqs} created, "
            f"{len(GENERAL_FAQS) - created_faqs} updated."
        )

        created_popular = 0
        for position, department_name in enumerate(POPULAR_DEPARTMENTS):
            department = Department.objects.filter(
                name=department_name,
            ).first()

            if department is None:
                self.stdout.write(
                    self.style.WARNING(
                        f"Skipping popular department '{department_name}' "
                        "(not found). Run seed_initial_configuration first."
                    )
                )
                continue

            _, created = PopularDepartment.objects.update_or_create(
                department=department,
                defaults={"position": position},
            )
            created_popular += 1 if created else 0

        self.stdout.write(
            f"Popular departments ready: {created_popular} created, "
            f"{len(POPULAR_DEPARTMENTS) - created_popular} updated."
        )

        app_info = ensure_app_info()
        self.stdout.write(
            f"App info ready: {app_info.application} {app_info.version} "
            f"(build {app_info.build})."
        )

        user = get_default_user()
        self.stdout.write(
            "Demo account ready: "
            f"{user.get_username()} with "
            f"{user.sessions.count()} device(s) and "
            f"{user.notifications.count()} notification(s)."
        )
