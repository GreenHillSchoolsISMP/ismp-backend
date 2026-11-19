"""Check that every ticket can be reached by the people who work on it.

    python manage.py check_ticket_routing          # report only
    python manage.py check_ticket_routing --fix    # also repair what is safe

Officers, supervisors and department heads only see tickets that match their
campus and department, so a ticket with no campus or no department, or one in a
place that has nobody to work it, is invisible to the people who should act.
Administrators see everything.

The report lists:

* open tickets with no campus or no department (service requests with a
  service can be repaired with ``--fix``: the department follows the service,
  as it does when a request is made), and
* every campus and department that has open tickets but no officer, no
  supervisor, or no department head to work them.

It never changes a ticket's campus, assignee, status or priority.
"""

from django.core.management.base import BaseCommand
from django.db.models import Count

from ismp.models import Incident, ServiceRequest, UserProfile

CLOSED = {"RESOLVED", "CLOSED"}


def open_incidents():
    return Incident.objects.filter(deleted_at__isnull=True).exclude(status__in=CLOSED)


def open_services():
    return ServiceRequest.objects.filter(
        deleted_at__isnull=True, ticket_type="SERVICE"
    ).exclude(status__in=CLOSED)


class Command(BaseCommand):
    help = (
        "Report open tickets that the people who work them cannot see, and "
        "places with no one to work them. --fix repairs a missing department "
        "on service requests."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--fix",
            action="store_true",
            help="Set a missing department on service requests from their service.",
        )

    def handle(self, *args, **options):
        fixed = 0
        if options["fix"]:
            for ticket in open_services().filter(
                department__isnull=True, service__isnull=False
            ).select_related("service"):
                ticket.department_id = ticket.service.department_id
                ticket.save(update_fields=["department"])
                fixed += 1
            self.stdout.write(f"Repaired {fixed} service request(s) with no department.")

        problems = 0

        for label, queryset, number_field in (
            ("incident", open_incidents(), "ticket_number"),
            ("service request", open_services(), "ticketNumber"),
        ):
            missing_campus = list(
                queryset.filter(campus__isnull=True).values_list(number_field, flat=True)
            )
            missing_department = list(
                queryset.filter(department__isnull=True).values_list(number_field, flat=True)
            )
            for reason, numbers in (
                ("no campus", missing_campus),
                ("no department", missing_department),
            ):
                if numbers:
                    problems += len(numbers)
                    shown = ", ".join(numbers[:10]) + (" ..." if len(numbers) > 10 else "")
                    self.stdout.write(
                        f"WARNING: {len(numbers)} open {label}(s) have {reason}, so "
                        f"officers, supervisors and heads cannot see them: {shown}"
                    )

        places = {}
        for queryset in (open_incidents(), open_services()):
            for row in (
                queryset.filter(campus__isnull=False, department__isnull=False)
                .values("campus_id", "campus__name", "department_id", "department__name")
                .annotate(n=Count("id"))
            ):
                key = (row["campus_id"], row["department_id"])
                entry = places.setdefault(
                    key, [row["campus__name"], row["department__name"], 0]
                )
                entry[2] += row["n"]

        def count(role, **where):
            return UserProfile.objects.filter(
                role=role, user__is_active=True, **where
            ).count()

        for (campus_id, department_id), (campus, department, tickets) in sorted(
            places.items(), key=lambda item: (item[1][0], item[1][1])
        ):
            officers = count("Campus Action Officer", campus_id=campus_id, department_id=department_id)
            supervisors = count("Department Supervisor", campus_id=campus_id, department_id=department_id)
            heads = count("Department Head", department_id=department_id)
            missing = [
                name
                for name, have in (
                    ("officer", officers),
                    ("supervisor", supervisors),
                    ("department head", heads),
                )
                if not have
            ]
            if missing:
                problems += 1
                self.stdout.write(
                    f"WARNING: {tickets} open ticket(s) at {campus} / {department} "
                    f"have no {', no '.join(missing)} placed there to work them."
                )

        if problems:
            self.stdout.write(f"{problems} routing problem(s) found.")
        else:
            self.stdout.write("Every open ticket can be reached by the people who work it.")
