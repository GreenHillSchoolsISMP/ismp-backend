"""Set a person's campus and department until Auth's admin screen can do it.

Auth decides the role, but campus and department are ISMP's own organisational
data, so they stay here. Until the Auth admin dashboard can carry them, this
command is how they are set::

    python manage.py set_profile_placement jdoe@greenhillacademy.ac.ug \
        --campus "Main Campus" --department "ICT"

    python manage.py set_profile_placement jdoe@greenhillacademy.ac.ug \
        --clear-department

Names are matched case-insensitively but must already exist: a typo should be
an error listing the real names, not a silently created campus that no report
will ever group with the others. The command refuses to guess which of several
same-named things is meant, because the model makes names unique anyway.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from ismp.models import Campus, Department, UserProfile

MISSING = object()


def _profile_for(email):
    """The profile whose user email (or username) is ``email``."""
    matches = list(
        UserProfile.objects.select_related("user", "campus", "department")
        .filter(Q(user__email__iexact=email) | Q(user__username__iexact=email))
        .order_by("pk")[:2]
    )
    if not matches:
        raise CommandError(
            f"No ISMP profile for {email}. A profile is created the first time "
            "the person signs in through Auth."
        )
    if len(matches) > 1:
        raise CommandError(
            f"{email} matches more than one ISMP profile; fix the duplicate "
            "accounts first."
        )
    return matches[0]


def _named(model, raw, label):
    """The ``model`` row called ``raw``, or a clear error listing the options."""
    name = str(raw or "").strip()
    if not name:
        raise CommandError(f"--{label} needs a name.")
    match = model.objects.filter(name__iexact=name).first()
    if match is None:
        known = ", ".join(model.objects.order_by("name").values_list("name", flat=True))
        raise CommandError(
            f"No {label} called '{name}'."
            + (f" Known {label}s: {known}." if known else "")
        )
    return match


class Command(BaseCommand):
    help = "Set or clear the campus and department on an ISMP profile by email."

    def add_arguments(self, parser):
        parser.add_argument("email", help="The person's GreenHill address.")
        parser.add_argument(
            "--campus",
            help="Campus name, matched case-insensitively.",
        )
        parser.add_argument(
            "--department",
            help="Department name, matched case-insensitively.",
        )
        parser.add_argument(
            "--clear-campus",
            action="store_true",
            help="Remove the campus instead of setting one.",
        )
        parser.add_argument(
            "--clear-department",
            action="store_true",
            help="Remove the department instead of setting one.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change without saving.",
        )

    def handle(self, *args, **options):
        if options["campus"] and options["clear_campus"]:
            raise CommandError("Use --campus or --clear-campus, not both.")
        if options["department"] and options["clear_department"]:
            raise CommandError("Use --department or --clear-department, not both.")

        email = options["email"].strip().lower()
        profile = _profile_for(email)

        campus = MISSING
        if options["clear_campus"]:
            campus = None
        elif options["campus"]:
            campus = _named(Campus, options["campus"], "campus")

        department = MISSING
        if options["clear_department"]:
            department = None
        elif options["department"]:
            department = _named(Department, options["department"], "department")

        if campus is MISSING and department is MISSING:
            raise CommandError(
                "Nothing to do: pass --campus/--department or "
                "--clear-campus/--clear-department."
            )

        changes = []
        fields = []
        if campus is not MISSING and profile.campus_id != (campus.pk if campus else None):
            profile.campus = campus
            changes.append(f"campus={campus.name if campus else 'none'}")
            fields.append("campus")
        if department is not MISSING and profile.department_id != (
            department.pk if department else None
        ):
            profile.department = department
            changes.append(f"department={department.name if department else 'none'}")
            fields.append("department")

        if not changes:
            self.stdout.write(f"{email}: already correct. Nothing to do.")
            return

        if not options["dry_run"]:
            profile.save(update_fields=fields)

        prefix = "[dry run] " if options["dry_run"] else ""
        self.stdout.write(
            self.style.SUCCESS(f"{prefix}{email}: {'; '.join(changes)}.")
        )
