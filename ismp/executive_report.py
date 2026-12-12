"""Consolidated executive performance report (DH-05).

Leadership compares performance across campuses. This module holds the
report endpoint. Administrators see every department on every campus.
Department Heads see only their own department, on every campus.
"""

import csv
import re
import statistics
from datetime import datetime

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Count
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
)
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.campus_queue import ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD
from ismp.models import Campus, Department, Incident, ServiceRequest
from ismp.oidc_auth import ISMPBearerRequired

DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


REPORT_ROLES = {ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD}


def report_role(user):
    """Return the user's role if they may open the report, else None.

    With placements enabled this is a capability question, not a label
    question: the report is a Department Head act, and an Administrator does
    not acquire it by being organisation-wide (decision 12). The label is
    returned because callers print it and branch on it, so the acting role's
    label is the honest answer either way.
    """

    if user is None or not user.is_authenticated:
        return None

    if access.placements_enabled():
        scope = access.scope_or_none(user)
        if scope is None or not scope.can(access.CAP_VIEW_EXECUTIVE_REPORT):
            return None
        return scope.role_label

    try:
        role = user.profile.role
    except ObjectDoesNotExist:
        return None
    return role if role in REPORT_ROLES else None


class CanViewExecutiveReport(BasePermission):
    message = (
        "Only an Administrator or Department Head can view executive reports."
    )

    def has_permission(self, request, view):
        return report_role(request.user) is not None


def _context_department(request):
    """Which single department this report is about, under placements.

    Returns ``(department, refusal)``. ``department`` is ``None`` for an
    Administrator, who reports across the whole school. A Department Head is
    held to the departments their placements actually cover, so they cannot
    name somebody else's department in the query string and read it.

    The report is a one-department document, so a Head whose placements cover
    several departments has to say which one they mean: the request is refused
    rather than quietly reporting on the first.
    """

    scope = access.scope_for_user(request.user)
    scope.require(access.CAP_VIEW_EXECUTIVE_REPORT)

    if scope.is_organisation:
        return None, None

    covered = {p.department_id for p in scope.placements if p.department_id}
    if not covered:
        return None, Response(
            {"detail": "Your placements do not name a department."},
            status=status.HTTP_403_FORBIDDEN,
        )

    raw = (request.query_params.get("department") or "").strip()
    if raw:
        if not raw.isdigit():
            return None, Response(
                {"department": ["Use the number of the department."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        chosen = int(raw)
        if not scope.allow(department_id=chosen):
            return None, Response(
                {"department": ["That department is outside your placement."]},
                status=status.HTTP_403_FORBIDDEN,
            )
    elif len(covered) == 1:
        chosen = next(iter(covered))
    else:
        return None, Response(
            {
                "department": [
                    "Choose a department; your placements cover more than one."
                ]
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    department = Department.objects.filter(pk=chosen).first()
    if department is None:
        return None, Response(
            {"department": ["There is no such department."]},
            status=status.HTTP_404_NOT_FOUND,
        )
    return department, None


def parse_date(value):
    """Return a date for a YYYY-MM-DD string, or None when it is invalid."""
    if not DATE_PATTERN.match(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_period(query_params):
    """Read the optional ``from`` and ``to`` dates.

    Returns ``(start, end, errors)``. ``start`` and ``end`` are dates, or
    None when there is no limit. ``errors`` is empty when the dates are valid.
    """
    dates = {}
    errors = {}

    for key in ("from", "to"):
        raw = query_params.get(key)
        if raw is None or raw.strip() == "":
            dates[key] = None
            continue

        parsed = parse_date(raw.strip())
        if parsed is None:
            errors[key] = "Enter a valid date as YYYY-MM-DD."
        dates[key] = parsed

    start, end = dates["from"], dates["to"]
    if not errors and start and end and end < start:
        errors["to"] = "The end date cannot be before the start date."

    return start, end, errors


def period_filter(field, start, end):
    """Return queryset filters limiting a date field to the period."""
    conditions = {}
    if start:
        conditions[f"{field}__date__gte"] = start
    if end:
        conditions[f"{field}__date__lte"] = end
    return conditions


def count_by_campus(model, date_field, start, end, **extra):
    """Return {campus_id: count} for live records created in the period."""
    rows = (
        model.objects.filter(
            deleted_at__isnull=True,
            **extra,
            **period_filter(date_field, start, end),
        )
        .order_by()
        .values("campus_id")
        .annotate(total=Count("id"))
    )
    return {row["campus_id"]: row["total"] for row in rows}


def resolved_hours_by_campus(model, created_field, start, end, **extra):
    """Return {campus_id: [hours, ...]} for records resolved in the period."""
    rows = model.objects.filter(
        deleted_at__isnull=True,
        resolved_at__isnull=False,
        **extra,
        **period_filter("resolved_at", start, end),
    ).values_list("campus_id", "resolved_at", created_field)

    hours = {}
    for campus_id, resolved_at, created in rows:
        seconds = (resolved_at - created).total_seconds()
        hours.setdefault(campus_id, []).append(seconds / 3600)
    return hours


def resolution_summary(hours):
    """Return the count, average and median of a list of hours."""
    if not hours:
        return {"resolved": 0, "average_hours": None, "median_hours": None}
    return {
        "resolved": len(hours),
        "average_hours": round(sum(hours) / len(hours), 2),
        "median_hours": round(statistics.median(hours), 2),
    }


def sla_by_campus(start, end, **extra):
    """Return {campus_id: counts} for incidents created in the period."""
    rows = Incident.objects.filter(
        deleted_at__isnull=True,
        **extra,
        **period_filter("created_at", start, end),
    ).values_list(
        "campus_id", "sla_due_at", "resolved_at", "status", "sla_paused_at"
    )

    now = timezone.now()
    counts = {}
    for campus_id, due, resolved, state, paused in rows:
        entry = counts.setdefault(
            campus_id,
            {"met": 0, "breached": 0, "pending": 0, "not_measured": 0},
        )
        if due is None:
            entry["not_measured"] += 1
        elif resolved is not None:
            entry["met" if resolved <= due else "breached"] += 1
        elif state in ("RESOLVED", "CLOSED"):
            entry["not_measured"] += 1
        elif paused is not None:
            entry["pending"] += 1
        elif now > due:
            entry["breached"] += 1
        else:
            entry["pending"] += 1
    return counts


def sla_summary(entry):
    """Add the compliance rate (a percentage) to a campus's SLA counts."""
    empty = {"met": 0, "breached": 0, "pending": 0, "not_measured": 0}
    entry = dict(entry or empty)
    measured = entry["met"] + entry["breached"]
    entry["compliance_rate"] = (
        round(entry["met"] * 100 / measured, 1) if measured else None
    )
    return entry


def merge_sla(sla):
    """Add up the SLA counts of every campus."""
    total = {"met": 0, "breached": 0, "pending": 0, "not_measured": 0}
    for entry in sla.values():
        for key in total:
            total[key] += entry[key]
    return total


def build_report(start, end, department=None):
    """Return ``(blocks, totals)`` for the report.

    ``blocks`` has one block per campus, including campuses with no
    tickets, plus an Unassigned block when records have no campus.
    ``totals`` covers every record, worked out from the records themselves.
    """
    scope = {"department": department} if department else {}
    incidents = count_by_campus(Incident, "created_at", start, end, **scope)
    tickets = count_by_campus(
        ServiceRequest,
        "createdAt",
        start,
        end,
        ticket_type="SERVICE",
        **scope,
    )

    incident_hours = resolved_hours_by_campus(
        Incident, "created_at", start, end, **scope
    )
    ticket_hours = resolved_hours_by_campus(
        ServiceRequest,
        "createdAt",
        start,
        end,
        ticket_type="SERVICE",
        **scope,
    )

    sla = sla_by_campus(start, end, **scope)

    def block(campus_id, name, location):
        incident_count = incidents.get(campus_id, 0)
        ticket_count = tickets.get(campus_id, 0)
        return {
            "id": campus_id,
            "name": name,
            "location": location,
            "volumes": {
                "incidents": incident_count,
                "tickets": ticket_count,
                "total": incident_count + ticket_count,
            },
            "resolution_times": resolution_summary(
                incident_hours.get(campus_id, [])
                + ticket_hours.get(campus_id, [])
            ),
            "sla": sla_summary(sla.get(campus_id)),
        }

    campuses = Campus.objects.order_by("name", "id").values(
        "id", "name", "location"
    )
    blocks = [
        block(campus["id"], campus["name"], campus["location"])
        for campus in campuses
    ]

    unassigned = block(None, "Unassigned", "")
    if (
        unassigned["volumes"]["total"]
        or unassigned["resolution_times"]["resolved"]
    ):
        blocks.append(unassigned)

    all_hours = [
        hours
        for group in (incident_hours, ticket_hours)
        for campus_hours in group.values()
        for hours in campus_hours
    ]
    totals = {
        "volumes": {
            "incidents": sum(incidents.values()),
            "tickets": sum(tickets.values()),
            "total": sum(incidents.values()) + sum(tickets.values()),
        },
        "resolution_times": resolution_summary(all_hours),
        "sla": sla_summary(merge_sla(sla)),
    }
    return blocks, totals


def compare_campuses(blocks):
    """Rank the real campuses (not Unassigned) on three measures."""
    campuses = [block for block in blocks if block["id"] is not None]

    def ranked(value_of, highest_first):
        rows = [
            (block, value_of(block))
            for block in campuses
            if value_of(block) is not None
        ]
        rows.sort(
            key=lambda row: (
                -row[1] if highest_first else row[1],
                row[0]["name"],
            )
        )
        return [
            {"id": block["id"], "name": block["name"], "value": value}
            for block, value in rows
        ]

    return {
        "most_tickets": ranked(lambda b: b["volumes"]["total"], True),
        "fastest_resolution": ranked(
            lambda b: b["resolution_times"]["average_hours"], False
        ),
        "best_sla": ranked(lambda b: b["sla"]["compliance_rate"], True),
    }


CSV_COLUMNS = [
    "Campus",
    "Location",
    "Incidents",
    "Service tickets",
    "Total tickets",
    "Resolved",
    "Average resolution hours",
    "Median resolution hours",
    "SLA met",
    "SLA breached",
    "SLA pending",
    "SLA not measured",
    "SLA compliance %",
]


def safe_cell(value):
    """Return a CSV cell, stopping spreadsheets from running text as a formula."""
    if value is None:
        return ""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def csv_row(name, location, data):
    """Return one CSV row from a campus block or from the totals."""
    volumes = data["volumes"]
    times = data["resolution_times"]
    sla = data["sla"]
    values = (
        name,
        location,
        volumes["incidents"],
        volumes["tickets"],
        volumes["total"],
        times["resolved"],
        times["average_hours"],
        times["median_hours"],
        sla["met"],
        sla["breached"],
        sla["pending"],
        sla["not_measured"],
        sla["compliance_rate"],
    )
    return [safe_cell(value) for value in values]


def export_filename(start, end):
    """Return a file name that shows the period of the report."""
    parts = ["executive-report"]
    if start:
        parts.append("from-" + start.isoformat())
    if end:
        parts.append("to-" + end.isoformat())
    return "-".join(parts) + ".csv"


def report_csv(blocks, totals, start, end):
    """Return the report as a downloadable CSV response."""
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    filename = export_filename(start, end)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(CSV_COLUMNS)
    for block in blocks:
        writer.writerow(csv_row(block["name"], block["location"], block))
    writer.writerow(csv_row("All campuses", "", totals))
    return response


class ExecutiveReportView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewExecutiveReport]

    @extend_schema(
        tags=["Executive Reports"],
        summary="Consolidated executive performance report",
        description=(
            "Administrator or Department Head (own department only). Compares performance across all campuses: "
            "volumes, SLA compliance, resolution times and spend. Use the "
            "optional from and to dates to limit the period."
        ),
        parameters=[
            OpenApiParameter(
                "from",
                OpenApiTypes.DATE,
                description="First day of the period, as YYYY-MM-DD.",
            ),
            OpenApiParameter(
                "to",
                OpenApiTypes.DATE,
                description="Last day of the period, as YYYY-MM-DD.",
            ),
            OpenApiParameter(
                "export",
                OpenApiTypes.STR,
                description="Set to csv to download the report as a CSV file.",
            ),
        ],
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(
                description="A date is invalid or the range is backwards."
            ),
            403: OpenApiResponse(
                description="Only an Administrator or Department Head."
            ),
        },
    )
    def get(self, request):
        department = None
        if access.placements_enabled():
            department, refusal = _context_department(request)
            if refusal is not None:
                return refusal
        elif report_role(request.user) == ROLE_DEPARTMENT_HEAD:
            department = request.user.profile.department
            if department is None:
                return Response(
                    {"detail": "Your profile has no department."},
                    status=status.HTTP_403_FORBIDDEN,
                )

        start, end, errors = parse_period(request.query_params)
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        export = (request.query_params.get("export") or "").strip().lower()
        if export and export != "csv":
            return Response(
                {"export": "Only csv is supported."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        blocks, totals = build_report(start, end, department)

        if export == "csv":
            return report_csv(blocks, totals, start, end)

        return Response(
            {
                "report": "Consolidated Executive Performance Report",
                "period": {
                    "from": start.isoformat() if start else None,
                    "to": end.isoformat() if end else None,
                },
                "scope": {
                    "department": department.name if department else None,
                },
                "campuses": blocks,
                "totals": totals,
                "comparison": compare_campuses(blocks),
            }
        )
