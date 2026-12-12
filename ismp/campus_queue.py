"""Campus department queue (CA-01).

GET /technician/queue/ returns the incidents and service requests a signed-in
officer is allowed to see, scoped on the server by the role, campus and
department they are acting as. The client can filter and sort the result but
can never widen the scope.

This module deliberately reads ``request.user`` directly, so an anonymous
request can never open a work queue.

Two authorization worlds live here for the length of the rollout.
``ISMP_PLACEMENTS_ENABLED`` off means the old answer: one role, one campus, one
department, all read from ``UserProfile``. On means the new one: the role and
place come from the live :class:`~ismp.models.UserContext` and the
:class:`~ismp.models.RolePlacement` rows behind it, through
:mod:`ismp.access`. The functions in this module are the choke point every
other module already calls, so the flag reaches all of them at once.
"""

from datetime import timedelta

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Prefetch, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    inline_serializer,
)
from rest_framework import serializers
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access, context_service
from ismp.access import NotPermitted
from ismp.models import (
    Incident,
    IncidentSlaEscalation,
    ServiceRequest,
    Subcategory,
)
from ismp.oidc_auth import ISMPBearerRequired
from ismp.sla_config import load_calendar
from ismp.request_stage import lifecycle_stage
from ismp.resource_allocation import allocation_summary
from ismp.serviceformvalidation import field_key, field_label
from ismp.sla_display import sla_display_fields
from ismp.ticket_closure_info import annotate_reopened, closure_fields
from ismp.ticket_state import (
    STATE_ORDER,
    closure_flags,
    get_state,
    get_state_label,
    statuses_for_states,
)

# --- Roles ------------------------------------------------------------------

ROLE_OFFICER = "Action Officer"
ROLE_SUPERVISOR = "Department Supervisor"
ROLE_DEPARTMENT_HEAD = "Department Head"
ROLE_ADMINISTRATOR = "Administrator"

# Own campus and own department.
CAMPUS_DEPARTMENT_ROLES = {ROLE_OFFICER, ROLE_SUPERVISOR}
# All campuses, own department.
DEPARTMENT_WIDE_ROLES = {ROLE_DEPARTMENT_HEAD}
# Everything.
FULL_ACCESS_ROLES = {ROLE_ADMINISTRATOR}

# Every role that grants queue access.
QUEUE_ROLES = (
    CAMPUS_DEPARTMENT_ROLES | DEPARTMENT_WIDE_ROLES | FULL_ACCESS_ROLES
)

STATES = set(STATE_ORDER)


def role_for(user):
    """Return the ISMP role the account is *acting as*, or ``None``.

    The role is the one GreenHill Auth syncs to ``UserProfile.role``. Django's
    ``is_staff`` and ``is_superuser`` flags carry no ISMP meaning, so they are
    never a substitute for a role.

    Once ``ISMP_PLACEMENTS_ENABLED`` is on, the acting role is the one on the
    live context and *not* the profile's label. That distinction is the whole
    point: a person may hold several roles, and the profile can only record the
    strongest. Reading the context here means every existing
    ``role_for(user) == ROLE_...`` check follows the role the person chose,
    without editing each of them.
    """

    if user is None or not user.is_authenticated:
        return None

    if access.placements_enabled():
        context = access.live_context_row(user)
        if context is None or not access.context_is_live(context):
            return None
        return access.role_label_for_code(context.role_code)

    try:
        return user.profile.role
    except ObjectDoesNotExist:
        return None


def get_queue_scope(user):
    """Return ``(profile, filters)`` for a user who may use the queue.

    ``filters`` is a dict of field lookups applied to both tickets tables.
    Returns ``None`` when the user may not use the queue: not signed in, no
    profile, a role without queue access, or a scoped role with a missing
    campus or department (failing closed rather than showing everything).

    Once ``ISMP_PLACEMENTS_ENABLED`` is on, the filters come from the live
    context instead of the two profile columns. The contract is unchanged --
    a dict that callers splat into ``filter(**filters)`` -- so the 79 call
    sites keep working, while the meaning of the dict is now "what this
    person's placements cover" rather than "what one row says". A non-empty
    answer is never ``{}`` for a non-Administrator: the engine raises instead of
    handing back a filter that would match every ticket in the school.
    """

    if user is None or not user.is_authenticated:
        return None

    try:
        profile = user.profile
    except ObjectDoesNotExist:
        return None

    if access.placements_enabled():
        return _context_queue_scope(user, profile)

    if profile.role in FULL_ACCESS_ROLES:
        return profile, {}

    if profile.role in DEPARTMENT_WIDE_ROLES:
        if profile.department_id is None:
            return None
        return profile, {"department_id": profile.department_id}

    if profile.role in CAMPUS_DEPARTMENT_ROLES:
        if profile.campus_id is None or profile.department_id is None:
            return None
        return profile, {
            "campus_id": profile.campus_id,
            "department_id": profile.department_id,
        }

    return None


def _context_queue_scope(user, profile):
    """``get_queue_scope`` answered from the live context.

    A missing, expired or unfilterable context is a refusal, never a widening:
    the caller gets ``None`` and shows a 403, and the permission class has
    already produced the 409 that says *why*.
    """

    try:
        scope = access.scope_for_user(user)
        scope.filters  # force the AllScopeNotFilterable check inside the try
    except APIException:
        return None
    return profile, scope.filters


def queue_scope_for(user, *, capability=None):
    """``get_queue_scope`` that explains itself.

    Views that want to distinguish "not signed in", "not set up" and "not
    allowed" call this instead; the errors are DRF exceptions, so they render
    as 401/409/403 rather than all collapsing into a bare 403.
    """

    if not access.placements_enabled():
        result = get_queue_scope(user)
        if result is None:
            raise NotPermitted()
        return result

    scope = access.scope_for_user(user)
    if capability is not None:
        scope.require(capability)
    try:
        profile = user.profile
    except ObjectDoesNotExist as error:
        raise NotPermitted() from error
    return profile, scope.filters


class CanViewCampusQueue(BasePermission):
    message = "You do not have access to a campus department queue."

    def has_permission(self, request, view):
        if access.placements_enabled():
            # Resolve first: an account with no context, or one whose selection
            # was withdrawn, gets a 409 that tells the client what to do,
            # instead of a 403 that says nothing.
            context_service.resolve_for_request(request)
        return get_queue_scope(request.user) is not None


# --- Profile guard ----------------------------------------------------------
#
# The queue trusts the role, campus and department stored on a UserProfile.
# The profile update endpoint lets users edit those same fields, so without a
# guard anyone could grant themselves queue access or move to another campus.
# ismp.accounts uses this list to enforce that guard.

PROFILE_SCOPE_FIELDS = ("role", "campus", "department")


# --- Query parameters -------------------------------------------------------

INCIDENT_STATUSES = {value for value, _ in Incident.STATUS_CHOICES}
TICKET_STATUSES = {value for value, _ in ServiceRequest.STATUS_CHOICES}
ALL_STATUSES = INCIDENT_STATUSES | TICKET_STATUSES
PRIORITIES = {value for value, _ in Subcategory.PRIORITY_CHOICES}

# Workflow order, used when sorting by status.
STATUS_RANK = {
    "SUBMITTED": 0,
    "PENDING_APPROVAL": 1,
    "OPEN": 2,
    "REOPENED": 2,
    "IN_PROGRESS": 3,
    "PENDING": 4,
    "PENDING_PARTS": 4,
    "RESOLVED": 5,
    "CLOSED": 6,
}

# Oldest first; change this one constant to change the default order.
DEFAULT_ORDERING = "created_at"
SORT_KEYS = {
    "created_at": lambda item: item["created_at"],
    # None for service requests, which have no priority. Always listed last.
    "priority": lambda item: item["priority"],
    "status": lambda item: STATUS_RANK.get(item["status"], len(STATUS_RANK)),
    # None for incidents without a required-by time. Always listed last.
    "required_by": lambda item: item["required_by"],
}
MAX_OLDER_THAN_DAYS = 3650
ASSIGNED_FILTERS = {"ME", "UNASSIGNED"}
SUGGESTED_FILTERS = {"ME"}


def _parse_choices(params, name, allowed):
    """A comma-separated, case-insensitive list restricted to ``allowed``."""

    raw = params.get(name)
    if raw is None or not raw.strip():
        return None

    values = {
        part.strip().upper().replace("-", "_").replace(" ", "_")
        for part in raw.split(",")
        if part.strip()
    }
    unknown = sorted(values - allowed)
    if unknown:
        raise ValidationError(
            {
                name: [
                    (
                        f"Unsupported value(s): {', '.join(unknown)}. "
                        f"Allowed: {', '.join(sorted(allowed))}."
                    )
                ]
            }
        )
    return values


def _parse_older_than_days(params):
    raw = params.get("older_than_days")
    if raw is None or not raw.strip():
        return None

    try:
        days = int(raw)
    except ValueError:
        days = None

    if days is None or not 0 <= days <= MAX_OLDER_THAN_DAYS:
        raise ValidationError(
            {
                "older_than_days": [
                    (
                        "Enter a whole number of days between 0 and "
                        f"{MAX_OLDER_THAN_DAYS}."
                    )
                ]
            }
        )
    return days


def _parse_ordering(params):
    raw = (params.get("ordering") or "").strip()
    if not raw:
        return DEFAULT_ORDERING

    if raw.lstrip("-") not in SORT_KEYS:
        allowed = ", ".join(sorted(SORT_KEYS))
        raise ValidationError(
            {
                "ordering": [
                    (
                        f"Unsupported ordering '{raw}'. Use one of: "
                        f"{allowed}, optionally prefixed with '-' for "
                        "descending."
                    )
                ]
            }
        )
    return raw

def _parse_assigned(params):
    raw = (params.get("assigned") or "").strip()
    if not raw:
        return None

    value = raw.upper().replace("-", "_").replace(" ", "_")
    if value not in ASSIGNED_FILTERS:
        raise ValidationError(
            {
                "assigned": [
                    (
                        f"Unsupported value '{raw}'. "
                        "Allowed: me, unassigned."
                    )
                ]
            }
        )
    return value


def _parse_suggested(params):
    raw = (params.get("suggested") or "").strip()
    if not raw:
        return None

    value = raw.upper()
    if value not in SUGGESTED_FILTERS:
        raise ValidationError(
            {"suggested": [f"Unsupported value '{raw}'. Allowed: me."]}
        )
    return value

KIND_FILTERS = {"INCIDENT", "SERVICE"}
def _parse_kind(params):
    raw = (params.get("kind") or "").strip()
    if not raw:
        return None

    value = raw.upper()
    if value not in KIND_FILTERS:
        raise ValidationError(
            {"kind": [f"Unsupported value '{raw}'. Allowed: incident, service."]}
        )
    return value

def _parse_reopened(params):
    raw = (params.get("reopened") or "").strip().lower()
    if not raw:
        return None
    if raw not in {"true", "false"}:
        raise ValidationError(
            {"reopened": ["Unsupported value. Allowed: true, false."]}
        )
    return raw == "true"

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100


def _parse_positive_int(params, name, maximum=None):
    raw = (params.get(name) or "").strip()
    if not raw:
        return None

    try:
        value = int(raw)
    except ValueError:
        value = 0

    if value < 1 or (maximum is not None and value > maximum):
        limit = f" and at most {maximum}" if maximum else ""
        raise ValidationError(
            {name: [f"Enter a whole number of at least 1{limit}."]}
        )
    return value


def _parse_paging(params):
    """``(page, page_size)`` when the caller asked for pages, else None."""

    page = _parse_positive_int(params, "page")
    size = _parse_positive_int(params, "page_size", MAX_PAGE_SIZE)
    if page is None and size is None:
        return None
    return page or 1, size or DEFAULT_PAGE_SIZE

def _parse_statuses(params):
    """Combine the raw ``status`` filter with the display ``state`` filter."""

    statuses = _parse_choices(params, "status", ALL_STATUSES)
    states = _parse_choices(params, "state", STATES)
    if states is None:
        return statuses

    from_states = statuses_for_states(states)
    if statuses is None:
        return from_states
    return statuses & from_states

def parse_queue_params(query_params, user=None,):
    """Validate the query string. Unknown parameters are ignored."""

    return {
        "statuses": _parse_statuses(query_params),
        "priorities": _parse_choices(query_params, "priority", PRIORITIES),
        "older_than_days": _parse_older_than_days(query_params),
        "ordering": _parse_ordering(query_params),
        "assigned": _parse_assigned(query_params),
        "suggested": _parse_suggested(query_params),
        "reopened": _parse_reopened(query_params),
        "kind": _parse_kind(query_params),
        "user": user,
    }


# --- Querysets --------------------------------------------------------------
def _apply_assignment(queryset, params):
    """Apply the ``assigned`` filter: my tickets, or unclaimed tickets."""

    assigned = params.get("assigned")
    if assigned == "ME":
        return queryset.filter(assigned_to=params.get("user"))
    if assigned == "UNASSIGNED":
        # A ticket that auto-assignment only tagged, and nobody has accepted,
        # is still open for any officer to pick up.
        return queryset.filter(
            Q(assigned_to__isnull=True)
            | Q(auto_assigned=True, accepted_at__isnull=True)
        )
    return queryset


def _with_suggestions(queryset, params):
    """Apply the ``suggested`` filter and load each ticket's suggestions.

    The suggestions are fetched together with the tickets, so the number of
    database queries does not grow with the number of tickets.
    """

    if params.get("suggested") == "ME":
        queryset = queryset.filter(
            suggested_resolvers__resolver=params.get("user")
        )
    return queryset.prefetch_related("suggested_resolvers__resolver__profile")

def _incident_queryset(scope, params, now):
    queryset = Incident.objects.select_related(
        "department", "category", "subcategory", "campus", "school", "requester", "assigned_to__profile"
    ).prefetch_related(
        Prefetch(
            "sla_escalations",
            queryset=IncidentSlaEscalation.objects.order_by(
                "created_at", "id"
            ),
        )
    ).filter(deleted_at__isnull=True, **scope)
    queryset = annotate_reopened(queryset, "incident")
    if params.get("reopened") is not None:
        queryset = queryset.filter(was_reopened=params["reopened"])
    queryset = _apply_assignment(queryset, params)

    if params["statuses"] is not None:
        statuses = params["statuses"] & INCIDENT_STATUSES
        if not statuses:
            return queryset.none()
        queryset = queryset.filter(status__in=statuses)

    if params["priorities"] is not None:
        queryset = queryset.filter(priority__in=params["priorities"])

    if params["older_than_days"] is not None:
        cutoff = now - timedelta(days=params["older_than_days"])
        queryset = queryset.filter(created_at__lt=cutoff)

    return queryset


def _service_queryset(scope, params, now):
    # Legacy ticket_type="INCIDENT" rows are left out: incidents live in the
    # Incident table, so including them would duplicate tickets.
    queryset = ServiceRequest.objects.select_related(
        "service", "department", "campus", "school", "requester", "assigned_to__profile"
    ).filter(ticket_type="SERVICE", deleted_at__isnull=True, **scope)
    queryset = queryset.prefetch_related("allocations__resource")
    queryset = annotate_reopened(queryset, "service")
    if params.get("reopened") is not None:
        queryset = queryset.filter(was_reopened=params["reopened"])
    queryset = _apply_assignment(queryset, params)

    # Service requests have no priority, so a priority filter excludes them.
    if params["priorities"] is not None:
        return queryset.none()

    if params["statuses"] is not None:
        statuses = params["statuses"] & TICKET_STATUSES
        if not statuses:
            return queryset.none()
        queryset = queryset.filter(status__in=statuses)

    if params["older_than_days"] is not None:
        cutoff = now - timedelta(days=params["older_than_days"])
        queryset = queryset.filter(createdAt__lt=cutoff)

    return queryset


# --- Serialization and sorting ----------------------------------------------


def _age_days(created_at, now):
    return max((now - created_at).days, 0)

def _assignee_name(user):
    if user is None:
        return ""
    # A user without a profile has no ``profile`` attribute at all.
    profile = getattr(user, "profile", None)
    full_name = profile.full_name if profile is not None else ""
    return full_name or user.get_username()


def _suggestion_fields(ticket, viewer_id):
    """Whether the ticket is picked up, and who it is suggested for.

    A ticket is picked up when it has an assignee who has accepted it.
    ``suggested_for`` lists the officers a waiting ticket is suggested for.
    """

    suggestions = sorted(
        ticket.suggested_resolvers.all(),
        key=lambda suggestion: suggestion.resolver_id,
    )
    return {
        "picked_up": (
            ticket.assigned_to_id is not None
            and ticket.accepted_at is not None
        ),
        "suggested_for_me": any(
            suggestion.resolver_id == viewer_id for suggestion in suggestions
        ),
        "suggested_for": [
            {
                "id": suggestion.resolver_id,
                "name": _assignee_name(suggestion.resolver),
            }
            for suggestion in suggestions
        ],
    }

def _serialize_incident(incident, now, viewer_id=None):
    if incident.reporter_name:
        reported_by = incident.reporter_name
        
    elif incident.requester_id:
        reported_by = incident.requester.get_username()
    else:
        reported_by = ""

    escalations = list(incident.sla_escalations.all())
    current_episode_escalations = [
        event
        for event in escalations
        if event.episode == incident.sla_escalation_episode
    ]
    current_tier = max(
        (
            event.tier
            for event in current_episode_escalations
            if event.event_type != IncidentSlaEscalation.EVENT_AT_RISK
        ),
        default=None,
    )

    return {
        "ticket_number": incident.ticket_number,
        "kind": "incident",
        "title": incident.title,
        "status": incident.status,
        "state": get_state(incident.status),
        "state_label": get_state_label(incident.status),
        **closure_flags(incident),
        "priority": incident.priority,
        "sla": incident.sla,
        "required_by": incident.required_by,
        "category": incident.category.name,
        "subcategory": incident.subcategory.name,
        "location": incident.location,
        "campus_id": incident.campus_id,
        "campus": incident.campus.name,
        "school_id": incident.school_id,
        "school": incident.school.name if incident.school_id else "",
        "department_id": incident.department_id,
        "department": (
            incident.department.name if incident.department_id else ""
        ),
        "reported_by": reported_by,
        "assigned_to_id": incident.assigned_to_id,
        "assigned_to_name": _assignee_name(incident.assigned_to),
        "accepted_at": incident.accepted_at,
        "auto_assigned": incident.auto_assigned,
        "routing_reason": incident.routing_reason,
        **_suggestion_fields(incident, viewer_id),
        **closure_fields(incident),         
        "was_reopened": getattr(incident, "was_reopened", False),
        "created_at": incident.created_at,
        "age_days": _age_days(incident.created_at, now),
        "current_escalation_tier": current_tier,
        "escalation_history": [
            {
                "id": event.pk,
                "event_type": event.event_type,
                "reason": event.get_event_type_display(),
                "tier": event.tier,
                "episode": event.episode,
                "created_at": event.created_at,
            }
            for event in escalations
        ],
        "details": [],
        "lifecycle": None,
        "approved_at": None,
        "provided_at": None,
        "declined_at": None,
        "decline_reason": "",
        "allocation": None,
        "fulfilment_kind": None,
        "offer": {},
        "scheduled_start": None,
        "scheduled_end": None,
    }


def _answer_text(value):
    """An answer as a person reads it: a list is joined, a tick is Yes or No."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value)
    return str(value)


def _service_details(ticket):
    """What the requester answered on the service's own form, in its order.

    Each entry is ``{"key", "label", "type", "value"}``. Questions left blank
    are skipped, so the queue shows exactly what was filled in.
    """
    answers = ticket.service_details
    if not isinstance(answers, dict) or not answers or not ticket.service_id:
        return []

    details = []
    for field in ticket.service.form_fields or []:
        if not isinstance(field, dict):
            continue
        key = field_key(field)
        if key is None:
            continue
        value = answers.get(key)
        if value in (None, "", [], ()):
            continue
        details.append(
            {
                "key": key,
                "label": field_label(field, key),
                "type": (field.get("type") or "text"),
                "value": _answer_text(value),
            }
        )
    return details


def _serialize_service(ticket, now, viewer_id=None):
    return {
        "ticket_number": ticket.ticketNumber,
        "kind": "service",
        "title": ticket.title or ticket.category,
        "status": ticket.status,
        "state": get_state(ticket.status),
        "state_label": get_state_label(ticket.status),
        **closure_flags(ticket),
        "priority": None,
        "sla": None,
        "required_by": ticket.required_by,
        "category": ticket.category,
        "subcategory": ticket.service.name if ticket.service_id else "",
        "location": ticket.service_location,
        "campus_id": ticket.campus_id,
        "campus": ticket.campus.name if ticket.campus_id else "",
        "school_id": ticket.school_id,
        "school": ticket.school.name if ticket.school_id else "",
        "department_id": ticket.department_id,
        "department": (
            ticket.department.name if ticket.department_id else ""
        ),
        "reported_by": ticket.reportedBy,
        "assigned_to_id": ticket.assigned_to_id,
        "assigned_to_name": _assignee_name(ticket.assigned_to),
        "accepted_at": ticket.accepted_at,
        "auto_assigned": ticket.auto_assigned,
        "routing_reason": ticket.routing_reason,
        **_suggestion_fields(ticket, viewer_id),
        **closure_fields(ticket),
        "was_reopened": getattr(ticket, "was_reopened", False),
        "created_at": ticket.createdAt,
        "age_days": _age_days(ticket.createdAt, now),
        "current_escalation_tier": None,
        "escalation_history": [],
        "details": _service_details(ticket),
        "lifecycle": lifecycle_stage(ticket),
        "approved_at": ticket.approved_at,
        "provided_at": ticket.provided_at,
        "declined_at": ticket.declined_at,
        "decline_reason": ticket.decline_reason,
        "allocation": allocation_summary(ticket),
        "fulfilment_kind": ticket.service.fulfilment_kind if ticket.service_id else "task",
        "offer": ticket.offer or {},
        "scheduled_start": ticket.scheduled_start,
        "scheduled_end": ticket.scheduled_end,
    }


def sort_items(items, ordering):
    """Sort merged results. Items with no value for the field go last.

    Ties are broken by creation time (oldest first), then ticket number, so
    the order is the same on every request.
    """

    descending = ordering.startswith("-")
    key = SORT_KEYS[ordering.lstrip("-")]

    items.sort(key=lambda item: (item["created_at"], item["ticket_number"]))
    present = [item for item in items if key(item) is not None]
    missing = [item for item in items if key(item) is None]
    present.sort(key=key, reverse=descending)
    return present + missing


# --- API schema (documentation only) ----------------------------------------

QueueResponseSerializer = inline_serializer(
    name="CampusQueueResponse",
    fields={
        "count": serializers.IntegerField(),
        "scope": inline_serializer(
            name="CampusQueueScope",
            fields={
                "role": serializers.CharField(),
                "campus": serializers.CharField(allow_null=True),
                "department": serializers.CharField(allow_null=True),
            },
        ),
        "results": inline_serializer(
            name="CampusQueueItem",
            many=True,
            fields={
                "ticket_number": serializers.CharField(),
                "kind": serializers.ChoiceField(
                    choices=["incident", "service"]
                ),
                "title": serializers.CharField(),
                "status": serializers.CharField(),
                "state": serializers.ChoiceField(
                    choices=["OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED"],
                    allow_null=True,
                ),
                "state_label": serializers.CharField(),
                "priority": serializers.CharField(allow_null=True),
                "sla": serializers.CharField(allow_null=True),
                "required_by": serializers.DateTimeField(allow_null=True),
                "category": serializers.CharField(),
                "subcategory": serializers.CharField(),
                "location": serializers.CharField(),
                "campus_id": serializers.IntegerField(allow_null=True),
                "campus": serializers.CharField(),
                "school_id": serializers.IntegerField(allow_null=True),
                "school": serializers.CharField(),
                "department_id": serializers.IntegerField(allow_null=True),
                "department": serializers.CharField(),
                "reported_by": serializers.CharField(),
                "assigned_to_id": serializers.IntegerField(allow_null=True),
                "assigned_to_name": serializers.CharField(),
                "accepted_at": serializers.DateTimeField(allow_null=True),
                 "auto_assigned": serializers.BooleanField(),
                "routing_reason": serializers.CharField(allow_blank=True),
                "picked_up": serializers.BooleanField(),
                "suggested_for_me": serializers.BooleanField(),
                "suggested_for": inline_serializer(
                    name="CampusQueueSuggestedFor",
                    many=True,
                    fields={
                        "id": serializers.IntegerField(),
                        "name": serializers.CharField(),
                    },
                ),
                "created_at": serializers.DateTimeField(),
                "age_days": serializers.IntegerField(),
                "current_escalation_tier": serializers.IntegerField(
                    allow_null=True
                ),
                "escalation_history": inline_serializer(
                    name="CampusQueueEscalationHistory",
                    many=True,
                    fields={
                        "id": serializers.IntegerField(),
                        "event_type": serializers.ChoiceField(
                            choices=IncidentSlaEscalation.EVENT_CHOICES
                        ),
                        "reason": serializers.CharField(),
                        "tier": serializers.IntegerField(),
                        "episode": serializers.IntegerField(),
                        "created_at": serializers.DateTimeField(),
                    },
                ),
                "lifecycle": serializers.ChoiceField(
                    choices=["pending", "approved", "provided", "completed", "declined"],
                    allow_null=True,
                ),
                "approved_at": serializers.DateTimeField(allow_null=True),
                "provided_at": serializers.DateTimeField(allow_null=True),
                "declined_at": serializers.DateTimeField(allow_null=True),
                "decline_reason": serializers.CharField(allow_blank=True),
                "allocation": inline_serializer(
                    name="CampusQueueAllocation",
                    fields={
                        "id": serializers.IntegerField(),
                        "resource_id": serializers.IntegerField(),
                        "resource": serializers.CharField(),
                        "code": serializers.CharField(),
                        "quantity": serializers.IntegerField(),
                        "status": serializers.CharField(),
                        "starts_at": serializers.DateTimeField(),
                        "ends_at": serializers.DateTimeField(allow_null=True),
                        "condition": serializers.CharField(allow_blank=True),
                        "over_capacity": serializers.BooleanField(),
                        "bookable": serializers.BooleanField(),
                    },
                    allow_null=True,
                ),
                "details": inline_serializer(
                    name="CampusQueueDetail",
                    many=True,
                    fields={
                        "key": serializers.CharField(),
                        "label": serializers.CharField(),
                        "type": serializers.CharField(),
                        "value": serializers.CharField(),
                    },
                ),
            },
        ),
    },
)


# --- View -------------------------------------------------------------------


class CampusQueueView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewCampusQueue]

    @extend_schema(
        tags=["Tickets"],
        summary=(
            "Campus department queue (Action Officer / "
            "Field Technician)"
        ),
        description=(
            "Tickets for the signed-in officer's own campus and department. "
            "Used by Level 2 (Action Officer, also called Field "
            "Technician); supervisors, department heads and administrators "
            "use the same endpoint with wider scope."
        ),
        parameters=[
            OpenApiParameter(
                "status",
                OpenApiTypes.STR,
                description=(
                    "Comma-separated statuses, e.g. OPEN,IN_PROGRESS. "
                    "Incidents: OPEN, IN_PROGRESS, PENDING, RESOLVED, "
                    "CLOSED. Service requests: SUBMITTED, PENDING_APPROVAL, "
                    "OPEN, IN_PROGRESS, RESOLVED."
                ),
            ),
            OpenApiParameter(
                "state",
                OpenApiTypes.STR,
                description=(
                    "Comma-separated display states: OPEN, IN_PROGRESS, "
                    "RESOLVED, CLOSED. In Progress also covers Pending and "
                    "Pending Parts; Open also covers Submitted and Pending "
                    "Approval. Combined with status, only tickets matching "
                    "both are returned."
                ),
            ),
            OpenApiParameter(
                "priority",
                OpenApiTypes.STR,
                description=(
                    "Comma-separated priorities, e.g. P1,P2. Incidents only; "
                    "service requests have no priority and are excluded."
                ),
            ),
            OpenApiParameter(
                "older_than_days",
                OpenApiTypes.INT,
                description=(
                    "Only tickets created more than this many days ago."
                ),
            ),
            OpenApiParameter(
                "assigned",
                OpenApiTypes.STR,
                description=(
                    "me returns only tickets assigned to the signed-in user "
                    "(for a 'My Tickets' view); unassigned returns tickets "
                    "nobody has claimed. Leave empty for every ticket in "
                    "scope."
                ),
            ),
            OpenApiParameter(
                "suggested",
                OpenApiTypes.STR,
                description=(
                    "me returns only tickets suggested for the signed-in "
                    "user: tickets waiting for an officer to pick them up. "
                    "Leave empty for every ticket in scope."
                ),
            ),
                OpenApiParameter(
                "page",
                OpenApiTypes.INT,
                description="Page number, starting at 1. Enables paging.",
            ),
            OpenApiParameter(
                "kind",
                OpenApiTypes.STR,
                description="incident or service. Leave empty for both.",
            ),
            OpenApiParameter(
                "page_size",
                OpenApiTypes.INT,
                description=(
                    f"Tickets per page (1 to {MAX_PAGE_SIZE}, default "
                    f"{DEFAULT_PAGE_SIZE}). Without page or page_size, "
                    "every ticket in scope is returned."
                ),
            ),
            OpenApiParameter(
                "ordering",
                OpenApiTypes.STR,
                description=(
                    "created_at (default, oldest first), priority, status or "
                    "required_by. Prefix with '-' for descending. Tickets "
                    "with no priority or required_by are listed last."
                ),
            ),
        ],
        responses={
            200: QueueResponseSerializer,
            400: OpenApiResponse(
                description=(
                    "Invalid status, priority, older_than_days, assigned, "
                    "suggested or ordering value."
                )
            ),
            403: OpenApiResponse(
                description=(
                    "Not signed in, or the role has no queue access."
                )
            ),
        },
    )
    def get(self, request):
        profile, scope = get_queue_scope(request.user)
        paging = _parse_paging(request.query_params)
        params = parse_queue_params(request.query_params, request.user)
        now = timezone.now()

        incidents = _with_suggestions(
            _incident_queryset(scope, params, now), params
        )
        tickets = _with_suggestions(
            _service_queryset(scope, params, now), params
        )

        if params["kind"] == "SERVICE":
            incidents = incidents.none()
        if params["kind"] == "INCIDENT":
            tickets = tickets.none()

        calendar = load_calendar()
        items = [
            {
                **_serialize_incident(incident, now, request.user.pk),
                "sla_due_at": incident.sla_due_at,
                **sla_display_fields(incident, now, calendar),
            }
            for incident in incidents
        ] + [
            {
                **_serialize_service(ticket, now, request.user.pk),
                "sla_due_at": ticket.sla_due_at,
                **sla_display_fields(ticket, now, calendar),
            }
            for ticket in tickets
        ]
        items = sort_items(items, params["ordering"])

        total = len(items)
        page_info = {}
        if paging is not None:
            page, size = paging
            total_pages = max(1, -(-total // size))
            page = min(page, total_pages)
            start = (page - 1) * size
            items = items[start : start + size]
            page_info = {
                "page": page,
                "page_size": size,
                "total_pages": total_pages,
            }

        return Response(
            {
                "count": total,
                **page_info,
                "scope": {
                    "role": profile.role,
                    "campus": (
                        profile.campus.name if "campus_id" in scope else None
                    ),
                    "department": (
                        profile.department.name
                        if "department_id" in scope
                        else None
                    ),
                },
                "results": items,
            }
        )
        