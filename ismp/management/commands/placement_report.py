"""List the accounts the placement engine cannot place, and why.

The backfill migration prints this list once, on the day it runs. That is not
enough: people join, roles change, and an offering gets deactivated, so the
gaps reappear. This command is the same question asked on demand, so the
rollout has a to-do list rather than a memory of one.

It only reads. Nothing here writes a grant or a placement, because a placement
chosen by a script is exactly the guess the engine refuses to make.

    python manage.py placement_report
    python manage.py placement_report --strict   # exit 1 when anything is missing

Run it before turning ``ISMP_PLACEMENTS_ENABLED`` on, and every morning during
the first week afterwards.
"""

from collections import Counter

from django.core.management.base import BaseCommand

from ismp import access
from ismp.models import (
    CampusDepartmentOffering,
    RoleGrant,
    RolePlacement,
    UserProfile,
)

# The roles that work a queue. Staff, teachers and public reporters raise
# tickets; they are not placed anywhere and are not a gap.
OPERATIONAL_CODES = (
    access.ROLE_OFFICER,
    access.ROLE_SUPERVISOR,
    access.ROLE_DEPARTMENT_HEAD,
    access.ADMINISTRATOR_ROLE_CODE,
)

REASON_NO_GRANT = "no role grant"
REASON_NO_PLACEMENT = "no placement"
REASON_NO_OFFERING = "no recorded offering"


def _live_grants(user_id):
    return set(
        RoleGrant.objects.filter(user_id=user_id, revoked_at__isnull=True).values_list(
            "role_code", flat=True
        )
    )


def _live_placements(user_id):
    return set(
        RolePlacement.objects.filter(
            user_id=user_id, is_active=True, revoked_at__isnull=True
        ).values_list("role_code", flat=True)
    )


def _offering_exists(campus_id, department_id):
    if campus_id is None or department_id is None:
        return False
    return CampusDepartmentOffering.objects.filter(
        campus_id=campus_id, department_id=department_id, is_active=True
    ).exists()


def describe_gap(profile, role_code, grants, placements):
    """Why this account has no placement: a short reason and a longer clue."""

    if role_code not in grants:
        return (
            REASON_NO_GRANT,
            f"the profile says {profile.role} but no live grant records it; "
            "a sign-in through Auth will write one, or an administrator can",
        )

    if profile.department_id is None:
        return (REASON_NO_PLACEMENT, "the profile names no department")

    if role_code == access.ADMINISTRATOR_ROLE_CODE:
        return (REASON_NO_PLACEMENT, "an Administrator needs an organisation placement")

    if role_code == access.ROLE_DEPARTMENT_HEAD:
        return (REASON_NO_PLACEMENT, "a Department Head needs a department placement")

    if profile.campus_id is None:
        return (
            REASON_NO_PLACEMENT,
            f"{profile.department.name} with no campus: place one campus on "
            "purpose rather than widening them to every campus",
        )

    if not _offering_exists(profile.campus_id, profile.department_id):
        return (
            REASON_NO_OFFERING,
            f"{profile.department.name} is not recorded as running at "
            f"{profile.campus.name}; record the offering or move the person",
        )

    return (REASON_NO_PLACEMENT, "the offering exists but nobody made the placement")


class Command(BaseCommand):
    help = (
        "Report profiles with an operational role that have no grant or no "
        "placement, so the rollout has a to-do list. Reads only."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--summary-only",
            action="store_true",
            help="Print the counts without one line per account.",
        )
        parser.add_argument(
            "--strict",
            action="store_true",
            help="Exit with status 1 when any account is unplaced.",
        )

    def handle(self, *args, **options):
        profiles = UserProfile.objects.select_related(
            "user", "campus", "department"
        ).order_by("user__username")

        operational = 0
        placed = 0
        gaps = []

        for profile in profiles:
            role_code = access.role_code_for_label(profile.role)
            if role_code not in OPERATIONAL_CODES:
                continue
            if profile.user is None or not profile.user.is_active:
                continue

            operational += 1
            grants = _live_grants(profile.user_id)
            placements = _live_placements(profile.user_id)
            if role_code in placements:
                placed += 1
                continue

            reason, detail = describe_gap(profile, role_code, grants, placements)
            gaps.append((profile, reason, detail))

        counts = Counter(reason for _, reason, _ in gaps)
        self._print_summary(operational, placed, counts)

        if gaps and not options["summary_only"]:
            self._print_gaps(gaps)

        if gaps and options["strict"]:
            raise SystemExit(1)

    def _print_summary(self, operational, placed, counts):
        self.stdout.write("placement report")
        self.stdout.write(f"  accounts with an operational role: {operational}")
        self.stdout.write(f"  placed and ready:                  {placed}")
        self.stdout.write(f"  not placed:                        {operational - placed}")
        for reason in (REASON_NO_GRANT, REASON_NO_PLACEMENT, REASON_NO_OFFERING):
            if counts.get(reason):
                self.stdout.write(f"    {reason}: {counts[reason]}")

    def _print_gaps(self, gaps):
        self.stdout.write("")
        self.stdout.write(f"  needs a person's decision ({len(gaps)}):")
        for profile, reason, detail in gaps:
            where = profile.department.name if profile.department_id else "no department"
            if profile.campus_id:
                where = f"{where} at {profile.campus.name}"
            self.stdout.write(
                f"    - {profile.user.username} ({profile.role}, {where}): "
                f"{reason} -- {detail}"
            )
