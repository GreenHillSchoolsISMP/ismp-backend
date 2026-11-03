"""Ticket search and filtering (Sprint 4).

GET /technician/tickets/search/ searches and filters incidents and service
requests together. It sits on top of the campus queue (CA-01): the server
scope from ``get_queue_scope`` is applied first and every filter here only
narrows it, so no query string can show a ticket the user could not already
see in their queue. The export (``ismp.ticket_export``) builds on the same
``build_querysets`` function, so a downloaded list always matches the screen.

Filters added on top of the queue's ``status``, ``state``, ``priority``,
``older_than_days``, ``assigned=me|unassigned``, ``suggested=me`` and
``ordering``:

* ``q``                 free-text search
* ``kind``              incident | service
* ``assigned``          also accepts ``assigned`` (someone owns it)
* ``assignee``          user id of the assigned officer
* ``sla_state``         ON_TRACK, AT_RISK, BREACHED, NO_SLA (incidents only)
* ``escalation_tier``   NONE, AT_RISK, BREACHED (incidents only)
* ``date_from`` / ``date_to``   created date range, inclusive (YYYY-MM-DD)
* ``campus`` / ``department``   narrow to one id inside the user's scope
* ``page`` / ``page_size``
"""

import re
from datetime import datetime, time, timedelta

from django.db import connections
from django.db.models import (
    Case,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Q,
    Value,
    When,
)
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.oidc_auth import ISMPBearerRequired
from ismp.campus_queue import (
    STATUS_RANK,
    CanViewCampusQueue,
    _incident_queryset,
    _parse_choices,
    _serialize_incident,
    _serialize_service,
    _service_queryset,
    _with_suggestions,
    get_queue_scope,
    parse_queue_params,
    sort_items,
)
from ismp.models import IncidentSlaEscalation
from ismp.sla_config import load_calendar
from ismp.sla_display import NO_SLA_FIELDS, sla_display_fields

# Same set the SLA escalation queue uses: a resolved or closed ticket is no
# longer running against its SLA. Kept here so this module stands alone; if
# ismp.sla_escalations.ACTIVE_INCIDENT_STATUSES changes, change this too.
ACTIVE_INCIDENT_STATUSES = {"OPEN", "IN_PROGRESS", "PENDING", "PENDING_PARTS"}

SLA_STATES = {"ON_TRACK", "AT_RISK", "BREACHED", "NO_SLA"}
ESCALATION_TIERS = {"NONE", "AT_RISK", "BREACHED"}
KINDS = {"INCIDENT", "SERVICE"}
ASSIGNED_VALUES = {"ME", "UNASSIGNED", "ASSIGNED"}

MAX_QUERY_LENGTH = 200
DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100

TICKET_NUMBER_PREFIX = re.compile(r"^(INC|REQ)-", re.IGNORECASE)

# Fields covered by full-text search. The GIN indexes in migration
# 0001_ticket_search_indexes are built over exactly these lists, in this
# order, with the same config. Change them together or the index goes unused.
SEARCH_CONFIG = "english"
INCIDENT_SEARCH_FIELDS = ("title", "description", "location")
SERVICE_SEARCH_FIELDS = ("title", "description", "category", "service_location")


# --- Parameter parsing -------------------------------------------------------


class _Masked:
    """Hide some query parameters from the queue's own parser."""

    def __init__(self, source, hidden):
        self._source = source
        self._hidden = hidden

    def get(self, name, default=None):
        if name in self._hidden:
            return default
        return self._source.get(name, default)


def _error(name, message):
    return ValidationError({name: [message]})


def _parse_int(params, name, minimum=1, maximum=None):
    raw = (params.get(name) or "").strip()
    if not raw:
        return None
    if not raw.isdigit() or int(raw) < minimum:
        raise _error(name, f"{name} must be a whole number of {minimum} or more.")
    value = int(raw)
    if maximum is not None and value > maximum:
        raise _error(name, f"{name} must be {maximum} or less.")
    return value


def _parse_date(params, name):
    raw = (params.get(name) or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        raise _error(name, "Use the format YYYY-MM-DD.") from None


def _parse_assigned(params):
    raw = (params.get("assigned") or "").strip()
    if not raw:
        return None
    value = raw.upper().replace("-", "_").replace(" ", "_")
    if value not in ASSIGNED_VALUES:
        raise _error(
            "assigned",
            f"Unsupported value '{raw}'. Allowed: me, assigned, unassigned.",
        )
    return value


def _parse_kind(params):
    values = _parse_choices(params, "kind", KINDS)
    if values is None or len(values) == len(KINDS):
        return None
    return next(iter(values))


def parse_search_params(query_params, user):
    """Validate the query string; unknown parameters are ignored.

    Starts from the queue's own parsed parameters so ``status``, ``state``,
    ``priority``, ``older_than_days``, ``suggested`` and ``ordering`` behave
    identically.
    """

    # The queue parser only knows me/unassigned; "assigned" is handled here.
    params = parse_queue_params(_Masked(query_params, {"assigned"}), user)

    assigned = _parse_assigned(query_params)
    params["assigned"] = assigned if assigned in {"ME", "UNASSIGNED"} else None
    params["only_assigned"] = assigned == "ASSIGNED"

    query = (query_params.get("q") or "").strip()
    if len(query) > MAX_QUERY_LENGTH:
        raise _error("q", f"Search text must be {MAX_QUERY_LENGTH} characters or fewer.")

    date_from = _parse_date(query_params, "date_from")
    date_to = _parse_date(query_params, "date_to")
    if date_from and date_to and date_from > date_to:
        raise _error("date_from", "date_from must not be after date_to.")

    params.update(
        q=query,
        kind=_parse_kind(query_params),
        assignee_id=_parse_int(query_params, "assignee"),
        sla_states=_parse_choices(query_params, "sla_state", SLA_STATES),
        escalation_tiers=_parse_choices(
            query_params, "escalation_tier", ESCALATION_TIERS
        ),
        created_from=_midnight(date_from),
        # Exclusive upper bound: the whole of date_to is included.
        created_before=_midnight(date_to + timedelta(days=1)) if date_to else None,
        campus_id=_parse_int(query_params, "campus"),
        department_id=_parse_int(query_params, "department"),
        page=_parse_int(query_params, "page") or 1,
        page_size=_parse_int(query_params, "page_size", maximum=MAX_PAGE_SIZE)
        or DEFAULT_PAGE_SIZE,
    )
    return params


def _midnight(day):
    if day is None:
        return None
    return timezone.make_aware(datetime.combine(day, time.min))


# --- Querysets ---------------------------------------------------------------


def _annotate_escalations(queryset):
    """Flag incidents with an AT_RISK / BREACHED event in their current episode."""

    current = IncidentSlaEscalation.objects.filter(
        incident=OuterRef("pk"),
        episode=OuterRef("sla_escalation_episode"),
    )
    return queryset.annotate(
        esc_at_risk=Exists(current.filter(event_type="AT_RISK")),
        esc_breached=Exists(current.filter(event_type="BREACHED")),
    )


def _sla_state_q(states, now):
    active = Q(status__in=ACTIVE_INCIDENT_STATUSES)
    due = Q(sla_due_at__isnull=False)
    on_time = Q(sla_due_at__gte=now)
    running = Q(sla_paused_at__isnull=True)
    paused = Q(sla_paused_at__isnull=False)
    clauses = {
        "BREACHED": active & running & due & Q(sla_due_at__lt=now),
        "AT_RISK": active & running & on_time & Q(esc_at_risk=True),
        "ON_TRACK": active
        & ((running & on_time & Q(esc_at_risk=False)) | paused),
        "NO_SLA": active & Q(sla_due_at__isnull=True),

    }
    return _any(clauses[state] for state in states)

def _escalation_tier_q(tiers):
    active = Q(status__in=ACTIVE_INCIDENT_STATUSES)
    clauses = {
        "BREACHED": active & Q(esc_breached=True),
        "AT_RISK": active & Q(esc_at_risk=True, esc_breached=False),
        "NONE": active & Q(esc_at_risk=False, esc_breached=False),
    }
    return _any(clauses[tier] for tier in tiers)


def _any(clauses):
    combined = Q()
    for clause in clauses:
        combined |= clause
    return combined


def _assigned_q():
    # Mirrors the tracking page: a ticket auto-assignment only tagged, and
    # nobody has accepted, still counts as unassigned.
    return Q(assigned_to__isnull=False) & (
        Q(auto_assigned=False) | Q(accepted_at__isnull=False)
    )


def _text_filter(queryset, fields, number_field, query):
    """Full-text search on PostgreSQL, a per-word LIKE match elsewhere.

    A query that starts like a ticket number (INC-, REQ-) matches on the
    ticket number prefix instead, which uses its unique index.
    """

    if TICKET_NUMBER_PREFIX.match(query):
        return queryset.filter(**{f"{number_field}__istartswith": query})

    if connections[queryset.db].vendor == "postgresql":
        from django.contrib.postgres.search import SearchQuery, SearchVector

        return queryset.annotate(
            search_vector=SearchVector(*fields, config=SEARCH_CONFIG)
        ).filter(
            search_vector=SearchQuery(
                query, config=SEARCH_CONFIG, search_type="websearch"
            )
        )

    for word in query.split():
        queryset = queryset.filter(
            _any(Q(**{f"{field}__icontains": word}) for field in fields)
            | Q(**{f"{number_field}__icontains": word})
        )
    return queryset


def _common_filters(queryset, params, created_field):
    if params["campus_id"] is not None:
        queryset = queryset.filter(campus_id=params["campus_id"])
    if params["department_id"] is not None:
        queryset = queryset.filter(department_id=params["department_id"])
    if params["assignee_id"] is not None:
        queryset = queryset.filter(assigned_to_id=params["assignee_id"])
    if params["only_assigned"]:
        queryset = queryset.filter(_assigned_q())
    if params["created_from"] is not None:
        queryset = queryset.filter(**{f"{created_field}__gte": params["created_from"]})
    if params["created_before"] is not None:
        queryset = queryset.filter(**{f"{created_field}__lt": params["created_before"]})
    return queryset


def build_querysets(scope, params, now):
    """Return ``(incidents, services)``, both already inside ``scope``.

    The queue's own querysets apply the scope, status, priority, age and
    assignment filters; everything below only narrows them further.
    """

    incidents = _annotate_escalations(_incident_queryset(scope, params, now))
    services = _service_queryset(scope, params, now)

    if params["kind"] == "SERVICE":
        incidents = incidents.none()
    if params["kind"] == "INCIDENT":
        services = services.none()

    incidents = _common_filters(incidents, params, "created_at")
    services = _common_filters(services, params, "createdAt")

    # SLA state and escalation exist only on incidents, so, like the queue's
    # priority filter, asking for them leaves service requests out.
    if params["sla_states"] is not None:
        incidents = incidents.filter(_sla_state_q(params["sla_states"], now))
        services = services.none()
    if params["escalation_tiers"] is not None:
        incidents = incidents.filter(_escalation_tier_q(params["escalation_tiers"]))
        services = services.none()

    if params["q"]:
        incidents = _text_filter(
            incidents, INCIDENT_SEARCH_FIELDS, "ticket_number", params["q"]
        )
        services = _text_filter(
            services, SERVICE_SEARCH_FIELDS, "ticketNumber", params["q"]
        )

    # The queue's "suggested for me" filter, plus one batched load of each
    # ticket's suggestions, so a row never costs a query of its own.
    incidents = _with_suggestions(incidents, params)
    services = _with_suggestions(services, params)

    return incidents, services


# --- Ordering ----------------------------------------------------------------


def db_order(kind, ordering):
    """Database ordering that agrees with ``sort_items`` for the same key.

    Used to take only the first ``page * page_size`` rows of each table, so a
    page never has to load every ticket.
    """

    descending = ordering.startswith("-")
    field = ordering.lstrip("-")
    created, number = (
        ("created_at", "ticket_number")
        if kind == "incident"
        else ("createdAt", "ticketNumber")
    )
    tie = [F(created).asc(), F(number).asc()]

    def direction(expression, **kwargs):
        return expression.desc(**kwargs) if descending else expression.asc(**kwargs)

    if field == "created_at":
        return [direction(F(created)), F(number).asc()]
    if field == "priority":
        # Service requests have no priority; they are listed last either way.
        return tie if kind == "service" else [direction(F("priority"))] + tie
    if field == "status":
        rank = Case(
            *[When(status=value, then=Value(r)) for value, r in STATUS_RANK.items()],
            default=Value(len(STATUS_RANK)),
            output_field=IntegerField(),
        )
        return [direction(rank)] + tie
    # required_by: tickets without one are listed last either way.
    return [direction(F("required_by"), nulls_last=True)] + tie


# --- Row serialization -------------------------------------------------------


def sla_state(incident, now):
    """Display SLA state: BREACHED, AT_RISK, ON_TRACK, NO_SLA, or None when
    the ticket is resolved or closed."""

    if incident.status not in ACTIVE_INCIDENT_STATUSES:
        return None
    if incident.sla_due_at is None:
        return "NO_SLA"
    if incident.sla_paused_at is not None:
        return "ON_TRACK"
    if incident.sla_due_at < now:
        return "BREACHED"
    return "AT_RISK" if incident.esc_at_risk else "ON_TRACK"


def escalation_tier(incident):
    if incident.status not in ACTIVE_INCIDENT_STATUSES:
        return None
    if incident.esc_breached:
        return "BREACHED"
    return "AT_RISK" if incident.esc_at_risk else "NONE"


def serialize_incident_row(incident, now, viewer_id=None, calendar=None):
    if calendar is None:
        calendar = load_calendar()
    row = _serialize_incident(incident, now, viewer_id)
    row.update(
        sla_due_at=incident.sla_due_at,
        sla_state=sla_state(incident, now),
        escalation_tier=escalation_tier(incident),
        **sla_display_fields(incident, now, calendar),
    )
    return row


def serialize_service_row(ticket, now, viewer_id=None, calendar=None):
    if calendar is None:
        calendar = load_calendar()
    row = _serialize_service(ticket, now, viewer_id)
    row.update(
        sla_due_at=ticket.sla_due_at,
        sla_state=None,
        escalation_tier=None,
        **sla_display_fields(ticket, now, calendar),
    )
    return row

def fetch_rows(
    incidents, services, ordering, now, offset=0, limit=None, viewer_id=None
):
    """Merged, sorted rows for ``[offset, offset + limit)`` (all if no limit)."""

    window = None if limit is None else offset + limit
    incident_rows = incidents.order_by(*db_order("incident", ordering))
    service_rows = services.order_by(*db_order("service", ordering))
    if window is not None:
        incident_rows = incident_rows[:window]
        service_rows = service_rows[:window]

    calendar = load_calendar()
    items = [
        serialize_incident_row(i, now, viewer_id, calendar)
        for i in incident_rows
    ] + [ serialize_service_row(s, now, viewer_id, calendar)
        for s in service_rows]
    items = sort_items(items, ordering)
    return items[offset:window]


def scope_summary(profile, scope):
    return {
        "role": profile.role,
        "campus": profile.campus.name if "campus_id" in scope else None,
        "department": (
            profile.department.name if "department_id" in scope else None
        ),
    }


# --- View --------------------------------------------------------------------

SEARCH_PARAMETERS = [
    OpenApiParameter("q", OpenApiTypes.STR, description=(
        "Free text. Matches title, description, location (and category for "
        "service requests). Text starting INC- or REQ- matches ticket "
        "numbers by prefix.")),
    OpenApiParameter("kind", OpenApiTypes.STR, description="incident or service."),
    OpenApiParameter("status", OpenApiTypes.STR, description="Comma-separated raw statuses."),
    OpenApiParameter("state", OpenApiTypes.STR, description="Comma-separated display states."),
    OpenApiParameter("priority", OpenApiTypes.STR, description="Comma-separated P1-P4. Incidents only."),
    OpenApiParameter("assigned", OpenApiTypes.STR, description="me, assigned or unassigned."),
    OpenApiParameter("suggested", OpenApiTypes.STR, description=(
        "me returns only tickets suggested for you: tickets waiting for an "
        "officer to pick them up.")),
    OpenApiParameter("assignee", OpenApiTypes.INT, description="User id of the assigned officer."),
    OpenApiParameter("sla_state", OpenApiTypes.STR, description=(
        "Comma-separated: ON_TRACK, AT_RISK, BREACHED, NO_SLA. Incidents "
        "only; applies to tickets that are not resolved or closed.")),
    OpenApiParameter("escalation_tier", OpenApiTypes.STR, description=(
        "Comma-separated: NONE, AT_RISK, BREACHED. The highest SLA escalation "
        "event recorded in the ticket's current episode. Incidents only.")),
    OpenApiParameter("date_from", OpenApiTypes.DATE, description="Created on or after (YYYY-MM-DD)."),
    OpenApiParameter("date_to", OpenApiTypes.DATE, description="Created on or before (YYYY-MM-DD)."),
    OpenApiParameter("older_than_days", OpenApiTypes.INT, description="Created more than this many days ago."),
    OpenApiParameter("campus", OpenApiTypes.INT, description="Narrow to one campus id inside your scope."),
    OpenApiParameter("department", OpenApiTypes.INT, description="Narrow to one department id inside your scope."),
    OpenApiParameter("ordering", OpenApiTypes.STR, description="created_at (default), priority, status or required_by; prefix '-' for descending."),
    OpenApiParameter("page", OpenApiTypes.INT, description="Page number, from 1."),
    OpenApiParameter("page_size", OpenApiTypes.INT, description=f"Default {DEFAULT_PAGE_SIZE}, maximum {MAX_PAGE_SIZE}."),
]


class TicketSearchView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewCampusQueue]

    @extend_schema(
        tags=["Tickets"],
        summary="Search and filter tickets in your queue scope",
        description=(
            "Searches incidents and service requests together, inside the "
            "signed-in user's role, campus and department scope. Filters "
            "only narrow that scope."
        ),
        parameters=SEARCH_PARAMETERS,
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        profile, scope = get_queue_scope(request.user)
        params = parse_search_params(request.query_params, request.user)
        now = timezone.now()

        incidents, services = build_querysets(scope, params, now)
        count = incidents.count() + services.count()

        page, page_size = params["page"], params["page_size"]
        rows = fetch_rows(
            incidents,
            services,
            params["ordering"],
            now,
            offset=(page - 1) * page_size,
            limit=page_size,
            viewer_id=request.user.pk,
        )

        return Response(
            {
                "count": count,
                "page": page,
                "page_size": page_size,
                "total_pages": -(-count // page_size),
                "scope": scope_summary(profile, scope),
                "results": rows,
            }
        )