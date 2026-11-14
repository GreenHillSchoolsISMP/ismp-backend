"""Seed the escalation rules into the SLA targets.

Three parts, all in minutes:

* ``unpicked_wait_minutes``: how long a ticket may sit unpicked before Tier 2
  is told. Baseline for every department: P1 30, P2 45, P3 and P4 24 hours.
  Life-safety P1 departments keep the faster times from the client matrix.
* ``tier2_elapsed_minutes`` / ``tier3_elapsed_minutes``: the client matrix
  steps, counted from when the ticket was raised. Emergencies (P1, P2) only.

A row is created only where the department has no target for the priority,
and it copies the platform default target minutes, so the SLA clock does not
change. A target that already has any escalation setting is left alone, so an
admin's edits are never overwritten. Safe to run again.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from ismp.models import Category, Department, SlaDefaultTarget, SLATarget

PRIORITIES = ("P1", "P2", "P3", "P4")

UNPICKED_BASELINE = {"P1": 30, "P2": 45, "P3": 1440, "P4": 1440}

# Faster "assigned within" times for P1 where life safety is involved.
FAST_P1_ASSIGN = {
    "Security": 10,
    "Transport": 5,
    "Sickbay (Infirmary)": 5,
    "Student Affairs": 15,
    "Boarding & Pastoral": 15,
}

STUDENT_AND_BOARDING = {"P1": (20, 45), "P2": (120, 240)}
ADMIN_AND_HR = {"P1": (30, 60), "P2": (30, None)}

# (tier2, tier3) minutes since the ticket was raised. None = no timed step.
ELAPSED = {
    "ICT": {"P1": (45, 120), "P2": (120, 240)},
    "Facilities Management": {"P1": (30, 90), "P2": (180, 360)},
    "Security": {"P1": (15, 20), "P2": (60, 120)},
    "Transport": {"P1": (15, 30), "P2": (45, None)},
    "Student Affairs": STUDENT_AND_BOARDING,
    "Boarding & Pastoral": STUDENT_AND_BOARDING,
    "Sickbay (Infirmary)": {"P1": (10, 15), "P2": (120, None)},
    "Kitchen & Catering": {"P1": (15, 30), "P2": (60, None)},
    "Administration": ADMIN_AND_HR,
    "HR": ADMIN_AND_HR,
    "Marketing & Communication": {"P1": (15, 30), "P2": (120, None)},
}

ESCALATION_FIELDS = (
    "unpicked_wait_minutes",
    "tier2_wait_minutes",
    "tier3_wait_minutes",
    "tier2_elapsed_minutes",
    "tier3_elapsed_minutes",
)


def rule_for(department_name, priority):
    """Return (unpicked, tier2, tier3) minutes for a department and priority."""

    unpicked = UNPICKED_BASELINE[priority]
    if priority == "P1":
        unpicked = FAST_P1_ASSIGN.get(department_name, unpicked)
    tier2, tier3 = ELAPSED.get(department_name, {}).get(priority, (None, None))
    return unpicked, tier2, tier3


class Command(BaseCommand):
    help = "Seed the escalation rules into the SLA targets."

    def add_arguments(self, parser):
        parser.add_argument(
            "--priorities",
            default=",".join(PRIORITIES),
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

        for department_name in ELAPSED:
            department = Department.objects.filter(name=department_name).first()
            categories = (
                list(Category.objects.filter(department=department))
                if department
                else []
            )
            if not categories:
                problems.append(
                    f"No department or category for '{department_name}'."
                )
                continue

            for category in categories:
                for priority in PRIORITIES:
                    if priority not in wanted:
                        continue
                    unpicked, tier2, tier3 = rule_for(department_name, priority)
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

                    target.unpicked_wait_minutes = unpicked
                    target.tier2_elapsed_minutes = tier2
                    target.tier3_elapsed_minutes = tier3
                    target.save()
                    if is_new:
                        created += 1
                    else:
                        updated += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Escalation rules ready: {created} created, "
                f"{updated} updated, {left_alone} left as configured."
            )
        )
        for problem in problems:
            self.stdout.write(self.style.WARNING(problem))