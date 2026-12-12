"""Place a person at a campus and department until the Auth admin screen can.

Auth decides the role, but campus and department are ISMP's own organisational
data, so they stay here. Until the Auth admin dashboard can carry them, this
command is how a placement is made::

    python manage.py set_profile_placement jdoe@greenhillacademy.ac.ug \
        --campus "Main Campus" --department "ICT"

    python manage.py set_profile_placement jdoe@greenhillacademy.ac.ug \
        --department "ICT"

    python manage.py set_profile_placement jdoe@greenhillacademy.ac.ug \
        --campus "Main Campus" --department "ICT" --offer --role "Action Officer"

Names are matched case-insensitively but must already exist: a typo should be
an error listing the real names, not a silently created campus that no report
will ever group with the others. The command refuses to guess which of several
same-named things is meant, because the model makes names unique anyway.

**Two modes, one command.** While ``ISMP_PLACEMENTS_ENABLED`` is off, writing
``UserProfile.campus`` and ``UserProfile.department`` *is* still the
authorization: the queue filters read those two columns, so the command does
exactly what it always did -- it mirrors the two fields and nothing else. That
keeps the tool in operators' hands during the rollout, and it keeps the command
from refusing a combination the database has not yet been told about.

With the engine on, the profile columns are display data and authority comes
from :class:`~ismp.models.RolePlacement`. The command then writes the placement
through :mod:`ismp.placement_service`, which insists that the campus really runs
the department (a :class:`~ismp.models.CampusDepartmentOffering`); ``--offer``
records that fact first when it is genuinely true, and a combination the
database does not support is an error rather than a quiet no-op.
``--clear-campus``/``--clear-department`` withdraw the role's placements.

Passing a department without a campus asks for a department-wide placement --
every campus. That is a real organisational fact and is never inferred, only
asked for.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from ismp import placement_service
from ismp.access import ROLE_LABELS, placements_enabled, role_code_for_label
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


def _role_code_from_label(raw):
    """The role code for a display label, or the code itself if given."""

    value = str(raw or "").strip()
    if not value:
        return None
    return role_code_for_label(value) or value


class Command(BaseCommand):
    help = (
        "Place a person at a campus/department (or department-wide) by email, "
        "creating the placement the authorization engine actually reads."
    )

    def add_arguments(self, parser):
        parser.add_argument("email", help="The person's GreenHill address.")
        parser.add_argument(
            "--campus",
            help="Campus name, matched case-insensitively.",
        )
        parser.add_argument(
            "--department",
            help=(
                "Department name, matched case-insensitively. Without --campus "
                "this creates a department-wide placement."
            ),
        )
        parser.add_argument(
            "--role",
            help=(
                "The role to place, as a label or a code "
                f"({', '.join(sorted(ROLE_LABELS.values()))}). "
                "Default: the role already on the profile, which is the one "
                "the person signs in with."
            ),
        )
        parser.add_argument(
            "--offer",
            action="store_true",
            help=(
                "Record that the department runs at the campus first, when that "
                "is true and nobody has recorded it yet."
            ),
        )
        parser.add_argument(
            "--default",
            action="store_true",
            help="Make this the account's default placement for the role.",
        )
        parser.add_argument(
            "--clear-campus",
            action="store_true",
            help=(
                "Remove the campus. With the engine on this also withdraws "
                "every placement of the role, because the two are one fact."
            ),
        )
        parser.add_argument(
            "--clear-department",
            action="store_true",
            help=(
                "Remove the department. With the engine on this also withdraws "
                "every placement of the role, because the two are one fact."
            ),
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
        user = profile.user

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

        enabled = placements_enabled()
        role_code = (
            _role_code_from_label(options["role"])
            or _role_code_from_label(profile.role)
            or ""
        )

        if options["dry_run"]:
            self.stdout.write(
                f"[dry run] {email}: {self._plan(campus, department, role_code, enabled)}."
            )
            return

        note = ""
        if enabled:
            note = self._write_placement(user, role_code, campus, department, options)

        changes = []
        fields = []
        if campus is not MISSING and profile.campus_id != (
            campus.pk if campus else None
        ):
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
            self.stdout.write(f"{email}: already correct. Nothing to do.{note}")
            return

        profile.save(update_fields=fields)

        self.stdout.write(
            self.style.SUCCESS(f"{email}: {'; '.join(changes)}.{note}")
        )

    def _plan(self, campus, department, role_code, enabled):
        """What the command would do, in words, without doing it."""

        bits = []
        if campus is not MISSING:
            bits.append(f"campus={campus.name if campus else 'none'}")
        if department is not MISSING:
            bits.append(f"department={department.name if department else 'none'}")
        plan = "would set " + ", ".join(bits)

        if not enabled:
            return plan

        if campus is None or department is None:
            return plan + f" and withdraw the {role_code} placements"
        if department is MISSING:
            return plan + " and withdraw the placements of this role"
        if campus is MISSING:
            return plan + f" and place {role_code} department-wide"
        return plan + f" and place {role_code} at that campus"

    def _write_placement(self, user, role_code, campus, department, options):
        """Write the placement the engine reads. Returns a note to print."""

        if not role_code:
            raise CommandError(
                "The profile has no role to place. Pass --role with one of: "
                + ", ".join(sorted(ROLE_LABELS.values()))
                + "."
            )

        if campus is None or department is None:
            count = placement_service.revoke_placement_for(user, role_code)
            return f" Withdrew {count} placement(s) of {role_code}."

        if department is MISSING:
            raise CommandError(
                "A campus placement needs a department: pass --department, or "
                "--clear-campus to withdraw the placements of this role."
            )

        target = {"department": department}
        if campus is not MISSING:
            target["campus"] = campus

        try:
            if options["offer"] and campus is not MISSING:
                placement_service.offer_campus_department(campus, department)
            placement = placement_service.place(
                user, role_code, is_default=options["default"], **target
            )
        except placement_service.PlacementError as error:
            raise CommandError(str(error)) from error

        return f" Placed {role_code} [{placement.scope_kind}] #{placement.pk}."
