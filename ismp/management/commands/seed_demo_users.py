"""Create the accounts that can use the demo login, while single sign-on is out.

With a roster (real people)::

    python manage.py seed_demo_users --roster demo_roster.json
    python manage.py seed_demo_users --roster demo_roster.json --remove

The roster is a JSON list, kept out of git. On a host with no shell access to
files, put the same JSON in the ``ISMP_DEMO_ROSTER`` environment variable
instead and run the command with no arguments::

    [
      {"email": "jane@example.com", "name": "Jane Doe", "role": "Administrator",
       "password": "a-strong-password"},
      {"email": "sam@example.com", "name": "Sam Roe", "role": "Department Head",
       "campus": "Main Campus", "department": "ICT"}
    ]

``password`` is optional: when it is left out a strong one is generated and
printed once. ``campus`` and ``department`` are optional too; people whose role
works inside one campus and department get the first of each when not named.

Without a roster, five throwaway accounts (one per role) are made, using
``--password`` or ``ISMP_DEMO_PASSWORD``::

    python manage.py seed_demo_users --password "choose-one"

Safety:

* Passwords are never in the code. They come from the roster or are generated.
* Each account is put in the "Demo login" group. Only that group can use the
  demo login, so nobody else's password works there.
* ``--remove`` takes the people on the roster out of the group and turns the
  demo login off for them; it deletes only the throwaway accounts.
* Run it on a demo database only. Anyone with a password has the access of
  the role, including Administrator.
"""

import json
import os
import secrets
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email

from ismp.demo_accounts import (
    DEMO_GROUP,
    FALLBACK_DOMAIN,
    FALLBACK_USERS,
    PLACED_ROLES,
)
from ismp.models import Campus, Department, UserProfile

MIN_PASSWORD = 8
ROLES = {value for value, _label in UserProfile.ROLE_CHOICES}


def _pick(model, name, label):
    """The named campus or department, or the first one when no name is given."""
    if name:
        match = model.objects.filter(name__iexact=str(name).strip()).first()
        if match is None:
            known = ", ".join(model.objects.order_by("name").values_list("name", flat=True))
            raise CommandError(
                f"No {label} called '{name}'."
                + (f" Known {label}s: {known}." if known else "")
            )
        return match
    return model.objects.order_by("pk").first()


def _load_roster(path):
    if path:
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except OSError as error:
            raise CommandError(f"Could not read the roster file: {error}") from error
    else:
        raw = os.environ.get("ISMP_DEMO_ROSTER", "")
    raw = raw.strip()
    if not raw:
        return None
    # Pasting into a host's settings page often drops the outer brackets or adds
    # quotes around the value; accept both rather than failing the deploy.
    if len(raw) > 1 and raw[0] == raw[-1] and raw[0] in "'\"":
        raw = raw[1:-1].strip()
    raw = raw.rstrip(",").rstrip()
    if raw.startswith("{"):
        raw = "[" + raw + "]"
    try:
        entries = json.loads(raw)
    except ValueError as error:
        raise CommandError(
            f"The roster is not valid JSON: {error}. It should start with [ "
            "and end with ], with one {...} per person between them."
        ) from error
    if not isinstance(entries, list) or not entries:
        raise CommandError("The roster must be a JSON list with at least one person.")

    cleaned, seen = [], set()
    for position, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise CommandError(f"Roster entry {position} must be an object.")
        email = str(entry.get("email", "")).strip().lower()
        try:
            validate_email(email)
        except ValidationError as error:
            raise CommandError(f"Roster entry {position}: '{email}' is not a valid email.") from error
        if email in seen:
            raise CommandError(
                f"Roster entry {position}: {email} is listed twice. "
                "An email can have only one role."
            )
        seen.add(email)
        role = str(entry.get("role", "")).strip()
        if role not in ROLES:
            raise CommandError(
                f"Roster entry {position} ({email}): role must be one of "
                + ", ".join(sorted(ROLES))
                + "."
            )
        password = entry.get("password")
        if password is not None and len(str(password)) < MIN_PASSWORD:
            raise CommandError(
                f"Roster entry {position} ({email}): the password needs at "
                f"least {MIN_PASSWORD} characters."
            )
        cleaned.append(
            {
                "email": email,
                "name": str(entry.get("name", "")).strip() or email,
                "role": role,
                "password": None if password is None else str(password),
                "campus": entry.get("campus"),
                "department": entry.get("department"),
            }
        )
    return cleaned


class Command(BaseCommand):
    help = (
        "Create (or reset) the accounts that can use the demo login: the "
        "people in a roster, or one throwaway account per role. "
        "Use --remove to take them away again."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--roster",
            help="JSON file listing the people (or set ISMP_DEMO_ROSTER to the JSON).",
        )
        parser.add_argument(
            "--password",
            help="Password for the throwaway accounts (or set ISMP_DEMO_PASSWORD).",
        )
        parser.add_argument("--campus", help="Campus for the throwaway accounts that need one.")
        parser.add_argument(
            "--department", help="Department for the throwaway accounts that need one."
        )
        parser.add_argument(
            "--remove",
            action="store_true",
            help="Turn the demo login off for these accounts.",
        )

    def handle(self, *args, **options):
        roster = _load_roster(options["roster"])
        if roster is not None:
            self._roster(roster, options)
        else:
            self._fallback(options)

    # ---- people on a roster ------------------------------------------------

    def _roster(self, roster, options):
        User = get_user_model()
        group, _ = Group.objects.get_or_create(name=DEMO_GROUP)

        if options["remove"]:
            for person in roster:
                user = User.objects.filter(username=person["email"]).first()
                if user is not None:
                    user.groups.remove(group)
                    self.stdout.write(f"  {person['email']}: demo login turned off")
            return

        self.stdout.write("Demo accounts:")
        for person in roster:
            email, role = person["email"], person["role"]
            placed = role in PLACED_ROLES
            campus = _pick(Campus, person["campus"], "campus") if placed else None
            department = _pick(Department, person["department"], "department") if placed else None

            password, generated = person["password"], False
            if password is None:
                password, generated = secrets.token_urlsafe(12), True
            try:
                validate_password(password)
            except ValidationError as error:
                raise CommandError(
                    f"{email}: {' '.join(error.messages)}"
                ) from error

            first, _, last = person["name"].partition(" ")
            user, _created = User.objects.get_or_create(
                username=email,
                defaults={"email": email, "first_name": first, "last_name": last},
            )
            user.email = email
            user.is_active = True
            user.set_password(password)
            user.save()
            user.groups.add(group)
            UserProfile.objects.update_or_create(
                user=user,
                defaults={
                    "full_name": person["name"],
                    "role": role,
                    "campus": campus,
                    "department": department,
                },
            )
            where = (
                f"{campus.name if campus else 'no campus'} / "
                f"{department.name if department else 'no department'}"
                if placed
                else "all campuses"
            )
            line = f"  {email:<40} {role:<24} {where}"
            if generated:
                line += f"   password: {password}"
            self.stdout.write(line)

    # ---- one throwaway account per role ------------------------------------

    def _fallback(self, options):
        User = get_user_model()
        usernames = [f"{name}@{FALLBACK_DOMAIN}" for name, *_ in FALLBACK_USERS]

        if options["remove"]:
            deleted, _ = User.objects.filter(username__in=usernames).delete()
            self.stdout.write(f"Removed the demo accounts ({deleted} rows deleted).")
            return

        password = options["password"] or os.environ.get("ISMP_DEMO_PASSWORD", "")
        if len(password) < MIN_PASSWORD:
            raise CommandError(
                f"Give a password of at least {MIN_PASSWORD} characters with "
                "--password or ISMP_DEMO_PASSWORD, or give a roster with --roster."
            )

        campus = _pick(Campus, options["campus"], "campus")
        department = _pick(Department, options["department"], "department")
        group, _ = Group.objects.get_or_create(name=DEMO_GROUP)

        self.stdout.write("Demo accounts (the same password for each):")
        for short, full_name, role, placed in FALLBACK_USERS:
            username = f"{short}@{FALLBACK_DOMAIN}"
            user, _created = User.objects.get_or_create(
                username=username,
                defaults={
                    "email": username,
                    "first_name": "Demo",
                    "last_name": full_name.removeprefix("Demo "),
                },
            )
            user.set_password(password)
            user.is_active = True
            user.save()
            user.groups.add(group)
            UserProfile.objects.update_or_create(
                user=user,
                defaults={
                    "full_name": full_name,
                    "role": role,
                    "campus": campus if placed else None,
                    "department": department if placed else None,
                },
            )
            where = (
                f"{campus.name if campus else 'no campus'} / "
                f"{department.name if department else 'no department'}"
                if placed
                else "all campuses"
            )
            self.stdout.write(f"  {username:<36} {role:<24} {where}")
