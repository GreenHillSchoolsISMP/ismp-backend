"""Seed the client's escalation matrix into the SLA targets.

Each row is (assign, tier2, tier3) in minutes since the ticket was raised.
``assign`` is the Tier 1 "assigned within" time, stored as the unpicked wait.
``None`` means the matrix gives no timed step for that tier.

A row is created only where the department has no target for the priority,
and it copies the platform default target minutes, so the SLA clock does not
change. A target that already has any escalation setting is left alone, so an
admin's edits are never overwritten. Safe to run again.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from ismp.models import Category, Department, SlaDefaultTarget, SLATarget

STUDENT_AND_BOARDING = {
    "P1": (15, 20, 45),
    "P2": (30, 120, 240),
    "P3": (None, 1440, None),
}

MATRIX = {
    "ICT": {
        "P1": (15, 45, 120),
        "P2": (30, 120, 240),
    },
    "Facilities Management": {
        "P1": (15, 30, 90),
        "P2": (60, 180, 360),
        "P3": (None, 2880, None),
        "P4": (None, 2880, None),
    },
    "Security": {
        "P1": (10, 15, 20),
        "P2": (15, 60, 120),
        "P3": (720, 1440, None),
    },
    "Transport": {
        "P1": (5, 15, 30),
        "P2": (30, 45, None),
        "P3": (None, 1440, None),
    },
    "Student Affairs": STUDENT_AND_BOARDING,
    "Boarding & Pastoral": STUDENT_AND_BOARDING,
    "Sickbay (Infirmary)": {
        "P1": (5, 10, 15),
        "P2": (None, 120, None),
        "P3": (None, 180, None),
    },
    "Kitchen & Catering": {
        "P1": (None, 15, 30),
        "P2": (None, 60, None),
        "P3": (None, 30, None),
    },
    "Administration": {
        "P1": (None, 30, 60),
        "P2": (None, 30, None),
    },
    "HR": {
        "P1": (None, 30, 60),
        "P2": (None, 30, None),
    },
    "Marketing & Communication": {
        "P1": (None, 15, 30),
        "P2": (None, 120, None),
    },
}

ESCALATION_FIELDS = (
    "unpicked_wait_minutes",
    "tier2_wait_minutes",
    "tier3_wait_minutes",
    "tier2_elapsed_minutes",
    "tier3_elapsed_minutes",
)


class Command(BaseCommand):
    help = "Seed the client escalation matrix into the SLA targets."

    def add_arguments(self, parser):
        parser.add_argument(
            "--priorities",
            default="P1,P2,P3,P4",
            help="Comma separated priorities to seed (default: all).",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        wanted = {
            item.strip().upper()
            for item in options["priorities"].split(",")
            if item.strip()
        }
        defaults = dict(
            SlaDefaultTarget.objects.values_list("priority", "target_minutes")
        )
        created = updated = left_alone = 0
        problems = []

        for department_name, rows in MATRIX.items():
            department = Department.objects.filter(name=department_name).first()
            categories = (
                list(Category.objects.filter(department=department))
                if department
                else []
            )
            if not categories:
                problems.append(f"No department or category for '{department_name}'.")
                continue

            for category in categories:
                for priority, (assign, tier2, tier3) in rows.items():
                    if priority not in wanted:
                        continue
                    target = SLATarget.objects.filter(
                        category=category, priority=priority
                    ).first()
                    is_new = target is None
                    if is_new:
                        minutes = defaults.get(priority)
                        if minutes is None:
                            problems.append(
                                f"No default target for {priority}; "
                                f"skipped {department_name}."
                            )
                            continue
                        target = SLATarget(
                            category=category,
                            priority=priority,
                            target_minutes=minutes,
                        )
                    elif any(
                        getattr(target, field) is not None
                        for field in ESCALATION_FIELDS
                    ):
                        left_alone += 1
                        continue

                    target.unpicked_wait_minutes = assign
                    target.tier2_elapsed_minutes = tier2
                    target.tier3_elapsed_minutes = tier3
                    target.save()
                    if is_new:
                        created += 1
                    else:
                        updated += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Escalation matrix ready: {created} created, "
                f"{updated} updated, {left_alone} left as configured."
            )
        )
        for problem in problems:
            self.stdout.write(self.style.WARNING(problem))