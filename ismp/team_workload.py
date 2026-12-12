"""Team workload: every Action Officer and what is on their desk.

GET team-workload/
    One row per officer with their open tickets, tickets still waiting to be
    accepted, overdue tickets and completed tickets, plus the totals for the
    page's summary cards. Incidents and service requests are always counted
    separately.

GET team-workload/officers/<user_id>/tickets/
    The tickets behind one officer's numbers: their open ones, or the ones
    they completed in the chosen period.

Who may see it is decided on the server, from the role on the profile:

* an Administrator sees every officer on every campus and department,
* a Department Head sees the officers of their own department, on every
  campus, and nothing else,
* every other role (supervisors included) is refused.

The page is read-only. The client can filter the result but can never widen
what the server allows it to see.
"""

from collections import defaultdict
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.auto_assignment import ticket_number, ticket_title
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    get_queue_scope,
    role_for,
)
from ismp.models import Department, Incident, ServiceRequest
from ismp.oidc_auth import ISMPBearerRequired
from ismp.sla_config import load_calendar
from ismp.sla_display import sla_display_fields
from ismp.ticket_state import (
    CLOSED,
    IN_PROGRESS,
    OPEN,
    RESOLVED,
    get_state_label,
    statuses_for_states,
)

WORKLOAD_ROLES = {ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD}

# "Open" is everything that is not resolved or closed: what is on a desk now.
OPEN_STATUSES = statuses_for_states({OPEN, IN_PROGRESS})
DONE_STATUSES = statuses_for_states({RESOLVED, CLOSED})

KIND_INCIDENT = "incident"
KIND_SERVICE = "service"
# The two kinds of ticket, with the names used in the payload and the field
# that holds the time a ticket was filed.
KINDS = (
    ("incidents", KIND_INCIDENT, Incident, "created_at"),
    ("service_requests", KIND_SERVICE, ServiceRequest, "createdAt"),
)

PERIODS = {"7": 7, "30": 30, "90": 90, "all": None}
DEFAULT_PERIOD = "30"
MAX_TICKETS_PER_KIND = 200


class CanViewTeamWorkload(BasePermission):
    message = "Only an administrator or a department head can see team workload."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        # role_for reads the acting role once placements are on, so a
        # Supervisor who is currently working as an Action Officer cannot open
        # the team view just because of the role their profile remembers.
        return scope is not None and role_for(request.user) in WORKLOAD_ROLES


def _tickets(model, **filters):
    """Live tickets of one kind (a deleted ticket is in the bin, not on a desk)."""
    queryset = model.objects.filter(deleted_at__isnull=True, **filters)
    if model is ServiceRequest:
        queryset = queryset.filter(ticket_type="SERVICE")
    return queryset


def _period(params):
    value = str(params.get("period") or DEFAULT_PERIOD)
    if value not in PERIODS:
        raise ValidationError(
            {"period": f"Choose one of: {', '.join(PERIODS)}."}
        )
    days = PERIODS[value]
    since = None if days is None else timezone.now() - timedelta(days=days)
    return value, since


def _int_param(params, name):
    raw = params.get(name)
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValidationError({name: "Use a number."}) from None


def _department_name(department_id, profile):
    """The department's name for the payload, without trusting the profile row.

    The id comes from the scope, so it is the department being reported on; the
    profile is only consulted to save a query in the common case where they
    happen to agree.
    """

    if not department_id:
        return None
    if profile is not None and profile.department_id == department_id:
        return profile.department.name if profile.department_id else None
    return (
        Department.objects.filter(pk=department_id)
        .values_list("name", flat=True)
        .first()
    )


def _officers(user, params):
    """The officers this person may see, narrowed by the page's filters."""
    profile, scope = get_queue_scope(user)

    if access.placements_enabled():
        # Who counts as an officer is a placement question now, not a profile
        # label: somebody who holds the role here belongs on this roster even if
        # their profile still remembers a stronger role. The location filters go
        # through the placements too, because a placed officer's profile columns
        # record where they *sit*, not where they work.
        scope_department = scope.get("department_id")
        requested = _int_param(params, "department")
        if (
            scope_department is not None
            and requested is not None
            and requested != scope_department
        ):
            # A department outside the scope is not shown, and is not an error:
            # the page asked to narrow, and there is nothing here to narrow to.
            return profile, scope, get_user_model().objects.none()

        officers = get_user_model().objects.filter(
            is_active=True,
            pk__in=access.role_holders_q(
                access.ROLE_OFFICER,
                department_id=(
                    scope_department if scope_department is not None else requested
                ),
                campus_id=_int_param(params, "campus"),
            ),
        )
    else:
        officers = get_user_model().objects.filter(
            is_active=True, profile__role=ROLE_OFFICER
        )
        # The scope comes from the role; filters can only narrow it further.
        if "department_id" in scope:
            officers = officers.filter(profile__department_id=scope["department_id"])
        department = _int_param(params, "department")
        if department is not None:
            officers = officers.filter(profile__department_id=department)
        campus = _int_param(params, "campus")
        if campus is not None:
            officers = officers.filter(profile__campus_id=campus)

    officers = officers.select_related(
        "profile__campus", "profile__department", "availability"
    )

    available = params.get("available")
    if available in ("true", "false"):
        # An officer with no availability row counts as available.
        if available == "true":
            officers = officers.exclude(availability__is_available=False)
        else:
            officers = officers.filter(availability__is_available=False)

    search = (params.get("search") or "").strip()
    if search:
        officers = officers.filter(
            Q(profile__full_name__icontains=search)
            | Q(username__icontains=search)
            | Q(email__icontains=search)
            | Q(first_name__icontains=search)
            | Q(last_name__icontains=search)
        )

    return profile, scope, officers.order_by("profile__full_name", "username")


def _unassigned(model, scope, params):
    """Open tickets nobody has picked up, in this person's scope.

    They belong to no officer, so only the campus and department filters apply
    to them, never the filters about officers.
    """
    queryset = _tickets(
        model, assigned_to__isnull=True, status__in=OPEN_STATUSES, **scope
    )
    department = _int_param(params, "department")
    if department is not None:
        queryset = queryset.filter(department_id=department)
    campus = _int_param(params, "campus")
    if campus is not None:
        queryset = queryset.filter(campus_id=campus)
    return queryset


def _name(user):
    profile = getattr(user, "profile", None)
    return (
        (profile.full_name if profile else "")
        or user.get_full_name()
        or user.get_username()
    )


def _is_overdue(ticket, now, calendar):
    """True when the SLA clock is running and the deadline has passed."""
    if ticket.sla_due_at is None:
        return False
    fields = sla_display_fields(ticket, now, calendar)
    remaining = fields["sla_remaining_minutes"]
    return fields["sla_clock"] == "running" and remaining is not None and remaining < 0


def _counts_by_officer(queryset):
    return {
        row["assigned_to_id"]: row["total"]
        for row in queryset.values("assigned_to_id").annotate(total=Count("pk"))
    }


def _pair(by_kind, officer_id):
    """The incident and service numbers of one officer, and their sum."""
    incidents = by_kind["incidents"].get(officer_id, 0)
    services = by_kind["service_requests"].get(officer_id, 0)
    return {"incidents": incidents, "service_requests": services, "total": incidents + services}


def _total(by_kind):
    incidents = sum(by_kind["incidents"].values())
    services = sum(by_kind["service_requests"].values())
    return {"incidents": incidents, "service_requests": services, "total": incidents + services}


def _hours(delta):
    return None if delta is None else round(delta.total_seconds() / 3600, 1)


def _officer_payload(officer, open_, awaiting, overdue, completed, averages):
    profile = officer.profile
    availability = getattr(officer, "availability", None)
    cap = availability.ticket_cap if availability else None
    is_available = availability.is_available if availability else True

    open_total = open_["total"]

    done_incidents = completed["incidents"]
    done_services = completed["service_requests"]
    average_incidents = averages["incidents"].get(officer.pk)
    average_services = averages["service_requests"].get(officer.pk)
    weighted = None
    if done_incidents + done_services:
        weighted = (
            (average_incidents.total_seconds() * done_incidents if average_incidents else 0)
            + (average_services.total_seconds() * done_services if average_services else 0)
        ) / (done_incidents + done_services) / 3600

    return {
        "id": officer.pk,
        "name": _name(officer),
        "email": officer.email,
        "campus_id": profile.campus_id,
        "campus": profile.campus.name if profile.campus_id else "",
        "department_id": profile.department_id,
        "department": profile.department.name if profile.department_id else "",
        "is_available": is_available,
        "ticket_cap": cap,
        "at_cap": cap is not None and open_total >= cap,
        "last_login_at": profile.last_login_at,
        "open": open_,
        "awaiting_acceptance": awaiting,
        "overdue": overdue,
        "completed": completed,
        "avg_resolution_hours": {
            "incidents": _hours(average_incidents),
            "service_requests": _hours(average_services),
            "overall": None if weighted is None else round(weighted, 1),
        },
    }


@extend_schema(
    tags=["Department Reports"],
    parameters=[
        OpenApiParameter("period", str, description="7, 30, 90 or all. Default 30."),
        OpenApiParameter("campus", int, description="Only officers of this campus."),
        OpenApiParameter("department", int, description="Only officers of this department."),
        OpenApiParameter("available", str, description="true or false."),
        OpenApiParameter("search", str, description="Part of an officer's name or email."),
    ],
    responses={200: OpenApiTypes.OBJECT},
)
class TeamWorkloadView(APIView):
    """Every officer in scope, with their open and completed tickets."""

    permission_classes = [ISMPBearerRequired, CanViewTeamWorkload]

    def get(self, request):
        period, since = _period(request.query_params)
        profile, scope, officer_query = _officers(request.user, request.query_params)
        officers = list(officer_query)
        officer_ids = [officer.pk for officer in officers]

        now = timezone.now()
        calendar = load_calendar()

        open_by_kind = {}
        awaiting_by_kind = {}
        overdue_by_kind = {}
        completed_by_kind = {}
        average_by_kind = {}

        for key, _kind, model, created_field in KINDS:
            mine = _tickets(model, assigned_to_id__in=officer_ids)
            open_tickets = mine.filter(status__in=OPEN_STATUSES)

            open_by_kind[key] = _counts_by_officer(open_tickets)
            awaiting_by_kind[key] = _counts_by_officer(
                open_tickets.filter(accepted_at__isnull=True)
            )

            overdue = defaultdict(int)
            for ticket in open_tickets.filter(sla_due_at__isnull=False):
                if _is_overdue(ticket, now, calendar):
                    overdue[ticket.assigned_to_id] += 1
            overdue_by_kind[key] = dict(overdue)

            done = mine.filter(status__in=DONE_STATUSES, resolved_at__isnull=False)
            if since is not None:
                done = done.filter(resolved_at__gte=since)
            rows = done.values("assigned_to_id").annotate(
                total=Count("pk"),
                average=Avg(
                    ExpressionWrapper(
                        F("resolved_at") - F(created_field),
                        output_field=DurationField(),
                    )
                ),
            )
            completed_by_kind[key] = {row["assigned_to_id"]: row["total"] for row in rows}
            average_by_kind[key] = {row["assigned_to_id"]: row["average"] for row in rows}

        # Tickets nobody has picked up yet, in the same scope and filters.
        unassigned_by_kind = {
            key: {None: _unassigned(model, scope, request.query_params).count()}
            for key, _kind, model, _created in KINDS
        }

        rows = []
        for officer in officers:
            rows.append(
                _officer_payload(
                    officer,
                    _pair(open_by_kind, officer.pk),
                    _pair(awaiting_by_kind, officer.pk),
                    _pair(overdue_by_kind, officer.pk),
                    _pair(completed_by_kind, officer.pk),
                    average_by_kind,
                )
            )
        # The busiest desk first.
        rows.sort(key=lambda row: (-row["open"]["total"], row["name"].lower()))

        unassigned = {
            "incidents": unassigned_by_kind["incidents"][None],
            "service_requests": unassigned_by_kind["service_requests"][None],
        }
        unassigned["total"] = unassigned["incidents"] + unassigned["service_requests"]

        return Response(
            {
                "period": period,
                "generated_at": now,
                "scope": {
                    "role": role_for(request.user) or profile.role,
                    "department_id": scope.get("department_id"),
                    "department": _department_name(
                        scope.get("department_id"), profile
                    ),
                },
                "summary": {
                    "officers": len(rows),
                    "available": sum(1 for row in rows if row["is_available"]),
                    "at_cap": sum(1 for row in rows if row["at_cap"]),
                    "open": _total(open_by_kind),
                    "awaiting_acceptance": _total(awaiting_by_kind),
                    "overdue": _total(overdue_by_kind),
                    "completed": _total(completed_by_kind),
                    "unassigned": unassigned,
                },
                "officers": rows,
            }
        )


def _ticket_row(kind, ticket, now, calendar):
    due = ticket.sla_due_at or (
        ticket.required_by if kind == KIND_SERVICE else None
    )
    return {
        "ticket_number": ticket_number(kind, ticket),
        "kind": kind,
        "title": ticket_title(kind, ticket),
        "status": ticket.status,
        "state_label": get_state_label(ticket.status),
        "priority": ticket.priority if kind == KIND_INCIDENT else None,
        "campus": ticket.campus.name if ticket.campus_id else "",
        "department": ticket.department.name if ticket.department_id else "",
        "created_at": ticket.created_at if kind == KIND_INCIDENT else ticket.createdAt,
        "due_at": due,
        "accepted": ticket.accepted_at is not None,
        "overdue": ticket.status in OPEN_STATUSES and _is_overdue(ticket, now, calendar),
        "resolved_at": ticket.resolved_at,
    }


@extend_schema(
    tags=["Department Reports"],
    parameters=[
        OpenApiParameter("state", str, description="open or completed. Default open."),
        OpenApiParameter("kind", str, description="incident, service or all. Default all."),
        OpenApiParameter("period", str, description="For completed: 7, 30, 90 or all."),
    ],
    responses={200: OpenApiTypes.OBJECT},
)
class TeamWorkloadTicketsView(APIView):
    """The tickets behind one officer's numbers."""

    permission_classes = [ISMPBearerRequired, CanViewTeamWorkload]

    def get(self, request, user_id):
        _profile, _scope, officers = _officers(request.user, {})
        # An officer outside this person's scope does not exist as far as they
        # can tell.
        officer = get_object_or_404(officers, pk=user_id)

        state = request.query_params.get("state", "open")
        if state not in ("open", "completed"):
            raise ValidationError({"state": "Choose open or completed."})
        wanted = request.query_params.get("kind", "all")
        if wanted not in ("all", KIND_INCIDENT, KIND_SERVICE):
            raise ValidationError({"kind": "Choose incident, service or all."})
        _period_value, since = _period(request.query_params)

        now = timezone.now()
        calendar = load_calendar()
        results = []
        counts = {}

        for key, kind, model, created_field in KINDS:
            if wanted not in ("all", kind):
                continue
            queryset = _tickets(model, assigned_to=officer).select_related(
                "campus", "department"
            )
            if state == "open":
                queryset = queryset.filter(status__in=OPEN_STATUSES).order_by(created_field)
            else:
                queryset = queryset.filter(
                    status__in=DONE_STATUSES, resolved_at__isnull=False
                ).order_by("-resolved_at")
                if since is not None:
                    queryset = queryset.filter(resolved_at__gte=since)

            counts[key] = queryset.count()
            results.extend(
                _ticket_row(kind, ticket, now, calendar)
                for ticket in queryset[:MAX_TICKETS_PER_KIND]
            )

        counts["total"] = sum(counts.values())
        return Response(
            {
                "officer": {
                    "id": officer.pk,
                    "name": _name(officer),
                    "campus": officer.profile.campus.name if officer.profile.campus_id else "",
                    "department": (
                        officer.profile.department.name
                        if officer.profile.department_id
                        else ""
                    ),
                },
                "state": state,
                "counts": counts,
                "truncated": any(
                    counts.get(key, 0) > MAX_TICKETS_PER_KIND for key, *_ in KINDS
                ),
                "results": results,
            }
        )


METRICS = ("open", "awaiting", "overdue", "unassigned", "completed")


@extend_schema(
    tags=["Department Reports"],
    parameters=[
        OpenApiParameter(
            "metric",
            str,
            required=True,
            description="open, awaiting, overdue, unassigned or completed.",
        ),
        OpenApiParameter("kind", str, description="incident, service or all. Default all."),
        OpenApiParameter("period", str, description="For completed: 7, 30, 90 or all."),
        OpenApiParameter("campus", int, description="Only this campus."),
        OpenApiParameter("department", int, description="Only this department."),
        OpenApiParameter("available", str, description="Officers: true or false."),
        OpenApiParameter("search", str, description="Officers: part of a name or email."),
    ],
    responses={200: OpenApiTypes.OBJECT},
)
class TeamWorkloadMetricTicketsView(APIView):
    """The tickets behind one summary number, across every officer in scope.

    ``open``, ``awaiting``, ``overdue`` and ``completed`` are the tickets of the
    officers the page is showing (the same filters apply); ``unassigned`` is the
    open tickets nobody has picked up, which belong to no officer.
    """

    permission_classes = [ISMPBearerRequired, CanViewTeamWorkload]

    def get(self, request):
        params = request.query_params
        metric = params.get("metric")
        if metric not in METRICS:
            raise ValidationError({"metric": f"Choose one of: {', '.join(METRICS)}."})
        wanted = params.get("kind", "all")
        if wanted not in ("all", KIND_INCIDENT, KIND_SERVICE):
            raise ValidationError({"kind": "Choose incident, service or all."})
        _period_value, since = _period(params)

        _profile, scope, officer_query = _officers(request.user, params)
        officer_ids = list(officer_query.values_list("pk", flat=True))

        now = timezone.now()
        calendar = load_calendar()
        results = []
        counts = {}
        truncated = False

        for key, kind, model, created_field in KINDS:
            if wanted not in ("all", kind):
                continue

            if metric == "unassigned":
                queryset = _unassigned(model, scope, params).order_by(created_field)
            else:
                queryset = _tickets(model, assigned_to_id__in=officer_ids)
                if metric == "completed":
                    queryset = queryset.filter(
                        status__in=DONE_STATUSES, resolved_at__isnull=False
                    )
                    if since is not None:
                        queryset = queryset.filter(resolved_at__gte=since)
                    queryset = queryset.order_by("-resolved_at")
                else:
                    queryset = queryset.filter(status__in=OPEN_STATUSES)
                    if metric == "awaiting":
                        queryset = queryset.filter(accepted_at__isnull=True)
                    if metric == "overdue":
                        queryset = queryset.filter(sla_due_at__isnull=False)
                    queryset = queryset.order_by(created_field)

            queryset = queryset.select_related(
                "campus", "department", "assigned_to__profile"
            )

            if metric == "overdue":
                # An overdue ticket is one whose SLA clock is running and past
                # its deadline, which is worked out per ticket.
                matching = [t for t in queryset if _is_overdue(t, now, calendar)]
                counts[key] = len(matching)
                shown = matching[:MAX_TICKETS_PER_KIND]
            else:
                counts[key] = queryset.count()
                shown = queryset[:MAX_TICKETS_PER_KIND]
            truncated = truncated or counts[key] > MAX_TICKETS_PER_KIND

            for ticket in shown:
                row = _ticket_row(kind, ticket, now, calendar)
                row["officer"] = (
                    {"id": ticket.assigned_to_id, "name": _name(ticket.assigned_to)}
                    if ticket.assigned_to_id
                    else None
                )
                results.append(row)

        # Both kinds in one list: the longest waiting first, or the latest
        # completed first.
        if metric == "completed":
            results.sort(key=lambda row: row["resolved_at"], reverse=True)
        else:
            results.sort(key=lambda row: row["created_at"])

        counts["incidents"] = counts.get("incidents", 0)
        counts["service_requests"] = counts.get("service_requests", 0)
        counts["total"] = counts["incidents"] + counts["service_requests"]
        return Response(
            {
                "metric": metric,
                "counts": counts,
                "truncated": truncated,
                "results": results,
            }
        )
