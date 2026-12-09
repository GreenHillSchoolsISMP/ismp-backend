"""Put one finished-work certificate on a local machine, so it can be clicked.

    python manage.py seed_certificate_demo --password "choose-one"

It makes one department's worth of people in one campus -- a Staff member, a
Campus Action Officer, a Department Supervisor, a Head of Department, an
Administrator and a Deputy Headteacher (a second Administrator) -- and one
service request raised by the Staff member, assigned to the officer and in
progress.

Local only. It refuses to run unless ``DEBUG`` is on and single sign-on is off,
so it can never plant accounts on a real deployment.
"""

import os
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ismp.demo_accounts import DEMO_GROUP
from ismp.models import Campus, Department, ServiceRequest, UserProfile

DOMAIN = "certificate.demo.greenhill.invalid"
MIN_PASSWORD = 8

# (short name, full name, ISMP role, does this role work inside one campus?)
PEOPLE = (
    ("staff", "Sara Staff", "Staff", True),
    ("officer", "Otto Officer", "Campus Action Officer", True),
    ("supervisor", "Sue Supervisor", "Department Supervisor", True),
    ("head", "Hank Head", "Department Head", True),
    ("administrator", "Anne Administrator", "Administrator", False),
    ("deputy", "Dora Deputy", "Administrator", False),
)


def _pick(model, name, label, default_create):
    """The named campus or department, else the first one, else a new one."""

    if name:
        match = model.objects.filter(name__iexact=str(name).strip()).first()
        if match is None:
            known = ", ".join(model.objects.values_list("name", flat=True))
            raise CommandError(
                f"No {label} called '{name}'."
                + (f" Known {label}s: {known}." if known else "")
            )
        return match
    match = model.objects.order_by("pk").first()
    if match is not None:
        return match
    return model.objects.create(name=default_create)


class Command(BaseCommand):
    help = (
        "Local only: create the people and the in-progress service request "
        "needed to walk through the completion certificate by hand."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--password",
            help="Password for the demo accounts (or set ISMP_DEMO_PASSWORD).",
        )
        parser.add_argument("--campus", help="Campus to put the demo people in.")
        parser.add_argument("--department", help="Department to put them in.")

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "seed_certificate_demo is for a local machine only: DEBUG is off."
            )
        if getattr(settings, "ISMP_AUTH_ENFORCED", False):
            raise CommandError(
                "seed_certificate_demo is for a local machine only: "
                "ISMP_AUTH_ENFORCED is on, so this looks like a deployment."
            )

        password = options["password"] or os.environ.get("ISMP_DEMO_PASSWORD", "")
        generated = False
        if not password:
            password, generated = secrets.token_urlsafe(12), True
        if len(password) < MIN_PASSWORD:
            raise CommandError(
                f"Give a password of at least {MIN_PASSWORD} characters with "
                "--password or ISMP_DEMO_PASSWORD."
            )
        try:
            validate_password(password)
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from error

        campus = _pick(Campus, options["campus"], "campus", "Main Campus")
        department = _pick(
            Department, options["department"], "department", "Facilities"
        )
        group, _created = Group.objects.get_or_create(name=DEMO_GROUP)

        people = self._people(password, group, campus, department)
        ticket = self._ticket(people, campus, department)

        self.stdout.write(self.style.SUCCESS("Completion certificate demo ready."))
        self.stdout.write(f"  Campus:     {campus.name}")
        self.stdout.write(f"  Department: {department.name}")
        self.stdout.write("  Accounts (all in the Demo login group):")
        for short, full_name, role, *_rest in PEOPLE:
            self.stdout.write(f"    {people[short].username:<44} {role:<24} {full_name}")
        if generated:
            self.stdout.write(f"  Password for all of them: {password}")
        else:
            self.stdout.write("  Password: the one you passed in.")
        self.stdout.write(
            f"  Ticket {ticket.ticketNumber} is {ticket.get_status_display()} and "
            f"assigned to {people['officer'].profile.full_name}."
        )

    def _people(self, password, group, campus, department):
        User = get_user_model()
        people = {}
        for short, full_name, role, placed in PEOPLE:
            username = f"{short}@{DOMAIN}"
            first, _, last = full_name.partition(" ")
            user, _created = User.objects.get_or_create(
                username=username,
                defaults={"email": username, "first_name": first, "last_name": last},
            )
            user.email = username
            user.is_active = True
            user.set_password(password)
            user.save()
            user.groups.add(group)
            UserProfile.objects.update_or_create(
                user=user,
                defaults={
                    "full_name": full_name,
                    "role": role,
                    "campus": campus if placed else None,
                    "department": department if placed else None,
                    "is_away": False,
                    "away_until": None,
                },
            )
            people[short] = user
        return people

    def _ticket(self, people, campus, department):
        officer = people["officer"]
        staff = people["staff"]
        now = timezone.now()
        ticket = ServiceRequest.objects.filter(
            ticket_type="SERVICE",
            requester=staff,
            department=department,
            campus=campus,
            title="Replace the broken projector in Room 12",
        ).first()
        if ticket is not None and ticket.status == "RESOLVED":
            # A finished ticket is no use for a walk-through: make a new one.
            ticket = None
        fields = {
            "status": "IN_PROGRESS",
            "requester": staff,
            "department": department,
            "campus": campus,
            "category": "Electrical",
            "title": "Replace the broken projector in Room 12",
            "description": (
                "The projector in Room 12 no longer switches on. It needs "
                "replacing before the end of the term."
            ),
            "reportedBy": staff.profile.full_name,
            "service_location": "Room 12, Block A",
            "urgency": "HIGH",
            "assigned_to": officer,
            "accepted_at": now,
            "approved_at": now,
            "approved_by": officer,
        }
        if ticket is None:
            return ServiceRequest.objects.create(ticket_type="SERVICE", **fields)
        for field, value in fields.items():
            setattr(ticket, field, value)
        ticket.save()
        return ticket
