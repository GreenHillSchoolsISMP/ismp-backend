"""Read-only API for the Executive Intelligence Dashboard (EID).

Five GET endpoints, all under ``/api/v1/operations/``:

    incidents/dashboard/          incident summary and breakdowns
    service-requests/dashboard/   service-request summary and breakdowns
    incidents/                    incident list (paginated)
    service-requests/             service-request list (paginated)
    work-orders/                  work-order list (paginated)

Access is by a dedicated bearer token held only by EID, listed in
``settings.EID_API_TOKENS``. The token opens these endpoints and nothing else.

Nothing here returns personal data: no reporter or requester name, email or
phone, no free-text description, and no officer names. Assignment is shown only
as a yes/no.

Common query parameters:

    start, end   YYYY-MM-DD, inclusive. Default: the last 365 days to today.
    campus       Campus id.
    department   Department id.
"""

import hmac
from collections import Counter
from datetime import datetime, timedelta

from django.conf import settings
from django.db.models import (
    Avg,
    Count,
    DurationField,
    ExpressionWrapper,
    F,
    OuterRef,
    Q,
    Subquery,
)
from django.db.models.functions import TruncMonth
from django.utils import timezone
from django.utils.text import slugify
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.authentication import (
    BaseAuthentication,
    get_authorization_header,
)
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework.generics import ListAPIView
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.executive_report import (
    build_report,
    compare_campuses,
    parse_period,
)
from ismp.models import (
    Campus,
    Incident,
    IncidentSlaEscalation,
    ServiceRequest,
    WorkOrder,
)

DONE_STATUSES = ("RESOLVED", "CLOSED")
SERIOUS_PRIORITIES = ("P1", "P2")
ESCALATED_FROM_TIER = 2
NEEDS_ATTENTION_LIMIT = 20
DEFAULT_WINDOW_DAYS = 365


# --------------------------------------------------------------------- access


class EidClient:
    """The caller behind a valid EID token. It is not a user account."""

    is_authenticated = True
    is_active = True
    is_anonymous = False
    pk = None
    username = "eid"


class EidTokenAuthentication(BaseAuthentication):
    """``Authorization: Bearer <token>``, checked against EID_API_TOKENS."""

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != b"bearer":
            return None
        if len(parts) != 2:
            raise AuthenticationFailed("Invalid Authorization header.")
        supplied = parts[1]
        tokens = [
            token.encode()
            for token in getattr(settings, "EID_API_TOKENS", ())
            if token
        ]
        # Compare against every token so timing does not reveal which matched.
        matched = False
        for token in tokens:
            if hmac.compare_digest(supplied, token):
                matched = True
        if not matched:
            raise AuthenticationFailed("Invalid token.")
        return (EidClient(), None)

    def authenticate_header(self, request):
        return "Bearer"


class EidTokenAuthenticationScheme(OpenApiAuthenticationExtension):
    """Shows the bearer token field in the API docs."""

    target_class = "ismp.eid_api.EidTokenAuthentication"
    name = "EidBearer"

    def get_security_definition(self, auto_schema):
        return {"type": "http", "scheme": "bearer"}


class IsEidClient(BasePermission):
    message = "An EID access token is required."

    def has_permission(self, request, view):
        return isinstance(request.user, EidClient)


class EidView:
    """Shared access rules: EID token only, read only."""

    authentication_classes = [EidTokenAuthentication]
    permission_classes = [IsEidClient]
    http_method_names = ["get", "head", "options"]


# ------------------------------------------------------------------ parameters


def _parse_date(raw, name):
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%d").date()
    except ValueError as error:
        raise ValidationError({name: "Use a date as YYYY-MM-DD."}) from error


def _parse_id(raw, name):
    raw = (raw or "").strip()
    if not raw:
        return None
    if not raw.isdigit():
        raise ValidationError({name: "Must be a numeric id."})
    return int(raw)


class Window:
    """The reporting window and filters read from the query string."""

    def __init__(self, params, default_to_window=True):
        today = timezone.localdate()
        raw_start = (params.get("start") or "").strip()
        raw_end = (params.get("end") or "").strip()
        end = _parse_date(raw_end, "end") if raw_end else None
        start = _parse_date(raw_start, "start") if raw_start else None
        if default_to_window:
            end = end or today
            start = start or (end - timedelta(days=DEFAULT_WINDOW_DAYS - 1))
        if start and end and end < start:
            raise ValidationError({"end": "The end date cannot be before start."})
        self.start = start
        self.end = end
        self.campus = _parse_id(params.get("campus"), "campus")
        self.department = _parse_id(params.get("department"), "department")

    def apply(self, queryset, date_field, campus=True, department=True):
        if self.start:
            queryset = queryset.filter(**{f"{date_field}__date__gte": self.start})
        if self.end:
            queryset = queryset.filter(**{f"{date_field}__date__lte": self.end})
        if campus and self.campus:
            queryset = queryset.filter(campus_id=self.campus)
        if department and self.department:
            queryset = queryset.filter(department_id=self.department)
        return queryset


WINDOW_PARAMETERS = [
    OpenApiParameter("start", OpenApiTypes.DATE, description="First day, YYYY-MM-DD. Default: 364 days before end."),
    OpenApiParameter("end", OpenApiTypes.DATE, description="Last day, YYYY-MM-DD. Default: today."),
    OpenApiParameter("campus", OpenApiTypes.INT, description="Campus id."),
    OpenApiParameter("department", OpenApiTypes.INT, description="Department id."),
]


# ------------------------------------------------------------------- helpers


def _months_between(start, end):
    year, month = start.year, start.month
    months = []
    while (year, month) <= (end.year, end.month):
        months.append(f"{year}-{month:02d}")
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return months


def _hours(duration):
    return round(duration.total_seconds() / 3600, 2) if duration else None


def _breakdown(queryset, id_field, label_field, count_key, code=False):
    """Count rows per group, largest first. A missing group shows as None."""
    rows = (
        queryset.order_by()
        .values(id_field, label_field)
        .annotate(n=Count("id"))
    )
    out = []
    for row in rows:
        label = row[label_field]
        item = {"id": row[id_field], "label": label or "Not set"}
        if code:
            item["code"] = slugify(label) if label else None
        item[count_key] = row["n"]
        out.append(item)
    out.sort(key=lambda item: (-item[count_key], item["label"]))
    return out


def _text_breakdown(counter, count_key):
    return [
        {"code": slugify(label) or "not-set", "label": label, count_key: n}
        for label, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


def _month_series(queryset, date_field, start, end, count_key):
    rows = (
        queryset.order_by()
        .annotate(month=TruncMonth(date_field))
        .values("month")
        .annotate(n=Count("id"))
    )
    counts = {
        timezone.localtime(r["month"]).strftime("%Y-%m")
        if timezone.is_aware(r["month"])
        else r["month"].strftime("%Y-%m"): r["n"]
        for r in rows
    }
    return [
        {"month": m, count_key: counts.get(m, 0)}
        for m in _months_between(start, end)
    ]


def _coverage(queryset, date_field, start, end):
    """Per campus: months that have records and months that do not."""
    months = _months_between(start, end)
    rows = (
        queryset.order_by()
        .annotate(month=TruncMonth(date_field))
        .values("campus_id", "month")
        .annotate(n=Count("id"))
    )
    seen = {}
    for row in rows:
        month = row["month"]
        if timezone.is_aware(month):
            month = timezone.localtime(month)
        seen.setdefault(row["campus_id"], set()).add(month.strftime("%Y-%m"))
    out = []
    for campus in Campus.objects.order_by("name", "id"):
        has = seen.get(campus.id, set())
        out.append(
            {
                "campus": campus.id,
                "code": slugify(campus.name),
                "label": campus.name,
                "months_with_records": len([m for m in months if m in has]),
                "months_without_records": [m for m in months if m not in has],
            }
        )
    return out


def _status_counts(model, prefix="s_"):
    return {
        f"{prefix}{code}": Count("id", filter=Q(status=code))
        for code, _label in model.STATUS_CHOICES
    }


def _status_summary(model, aggregate, prefix="s_"):
    return {
        code.lower(): aggregate[f"{prefix}{code}"]
        for code, _label in model.STATUS_CHOICES
    }


# ------------------------------------------------------------------ dashboards


class IncidentDashboardView(EidView, APIView):
    @extend_schema(
        tags=["Executive Reports"],
        summary="Incident dashboard",
        parameters=WINDOW_PARAMETERS,
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        window = Window(request.query_params)
        now = timezone.now()

        base = Incident.objects.filter(deleted_at__isnull=True)
        incidents = window.apply(base, "created_at")

        not_done = ~Q(status__in=DONE_STATUSES)
        overdue_q = (
            not_done & Q(sla_due_at__lt=now) & Q(sla_paused_at__isnull=True)
        )
        escalated_ids = IncidentSlaEscalation.objects.filter(
            tier__gte=ESCALATED_FROM_TIER
        ).values("incident_id")
        escalated_q = not_done & Q(id__in=escalated_ids)
        serious_open_q = not_done & Q(priority__in=SERIOUS_PRIORITIES)

        agg = incidents.aggregate(
            total=Count("id"),
            overdue=Count("id", filter=overdue_q),
            escalated=Count("id", filter=escalated_q),
            serious_open=Count("id", filter=serious_open_q),
            sla_met=Count(
                "id",
                filter=Q(
                    resolved_at__isnull=False,
                    sla_due_at__isnull=False,
                    resolved_at__lte=F("sla_due_at"),
                ),
            ),
            sla_late=Count(
                "id",
                filter=Q(
                    resolved_at__isnull=False,
                    sla_due_at__isnull=False,
                    resolved_at__gt=F("sla_due_at"),
                ),
            ),
            avg_resolution=Avg(
                ExpressionWrapper(
                    F("resolved_at") - F("created_at"),
                    output_field=DurationField(),
                ),
                filter=Q(resolved_at__isnull=False),
            ),
            **_status_counts(Incident),
        )
        breached = agg["sla_late"] + agg["overdue"]
        measured = agg["sla_met"] + breached
        avg_hours = _hours(agg["avg_resolution"])

        summary = {
            "total": agg["total"],
            **_status_summary(Incident, agg),
            "overdue": agg["overdue"],
            "escalated": agg["escalated"],
            "serious_open": agg["serious_open"],
            "avg_resolution_hours": avg_hours,
            "avg_resolution_days": round(avg_hours / 24, 2) if avg_hours is not None else None,
            "sla": {
                "met": agg["sla_met"],
                "breached": breached,
                "compliance_rate": (
                    round(agg["sla_met"] * 100 / measured, 1) if measured else None
                ),
            },
        }

        return Response(
            {
                "start": window.start.isoformat(),
                "end": window.end.isoformat(),
                "generated_at": now.isoformat(),
                "summary": summary,
                "by_campus": _breakdown(incidents, "campus_id", "campus__name", "incidents", code=True),
                "by_department": _breakdown(incidents, "department_id", "department__name", "incidents", code=True),
                "by_category": _breakdown(incidents, "category_id", "category__name", "incidents", code=True),
                "by_priority": self._by_priority(incidents),
                "by_status": [
                    {"code": code.lower(), "label": label, "incidents": agg[f"s_{code}"]}
                    for code, label in Incident.STATUS_CHOICES
                ],
                "by_source": self._by_source(incidents),
                "by_month": _month_series(incidents, "created_at", window.start, window.end, "incidents"),
                "coverage": _coverage(incidents, "created_at", window.start, window.end),
                "needs_attention": self._needs_attention(
                    incidents, overdue_q | escalated_q | serious_open_q, now
                ),
            }
        )

    @staticmethod
    def _by_priority(incidents):
        counts = Counter(incidents.order_by().values_list("priority", flat=True))
        labels = dict(Incident._meta.get_field("priority").choices)
        return [
            {"code": code.lower(), "label": label, "incidents": counts.get(code, 0)}
            for code, label in labels.items()
        ]

    @staticmethod
    def _by_source(incidents):
        counts = Counter(incidents.order_by().values_list("source", flat=True))
        labels = dict(Incident.SOURCE_CHOICES)
        return [
            {"code": code, "label": label, "incidents": counts.get(code, 0)}
            for code, label in labels.items()
        ]

    @staticmethod
    def _needs_attention(incidents, attention_q, now):
        rows = list(
            incidents.filter(attention_q)
            .select_related("campus", "category", "department")
            .order_by("sla_due_at", "-created_at")[:NEEDS_ATTENTION_LIMIT]
        )
        escalated = set(
            IncidentSlaEscalation.objects.filter(
                incident_id__in=[r.id for r in rows], tier__gte=ESCALATED_FROM_TIER
            ).values_list("incident_id", flat=True)
        )
        out = []
        for inc in rows:
            overdue = (
                inc.status not in DONE_STATUSES
                and inc.sla_due_at is not None
                and inc.sla_due_at < now
                and inc.sla_paused_at is None
            )
            reasons = []
            if overdue:
                reasons.append("overdue")
            if inc.id in escalated and inc.status not in DONE_STATUSES:
                reasons.append("escalated")
            if inc.priority in SERIOUS_PRIORITIES and inc.status not in DONE_STATUSES:
                reasons.append("serious_open")
            out.append(
                {
                    "id": inc.id,
                    "reference": inc.ticket_number,
                    "title": inc.title,
                    "campus": inc.campus.name,
                    "department": inc.department.name if inc.department else None,
                    "category": inc.category.name,
                    "priority": inc.priority,
                    "status": inc.status,
                    "sla_due_at": inc.sla_due_at,
                    "overdue": overdue,
                    "assigned": inc.assigned_to_id is not None,
                    "reasons": reasons,
                }
            )
        return out


class ServiceRequestDashboardView(EidView, APIView):
    @extend_schema(
        tags=["Executive Reports"],
        summary="Service-request dashboard",
        parameters=WINDOW_PARAMETERS,
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        window = Window(request.query_params)
        now = timezone.now()

        base = ServiceRequest.objects.filter(
            ticket_type="SERVICE", deleted_at__isnull=True
        )
        requests = window.apply(base, "createdAt")

        done_q = Q(status__in=DONE_STATUSES)
        declined_q = Q(declined_at__isnull=False)
        completed_q = done_q & ~declined_q
        overdue_q = (
            ~done_q & ~declined_q & Q(required_by__isnull=False, required_by__lt=now)
        )

        agg = requests.aggregate(
            total=Count("id"),
            completed=Count("id", filter=completed_q),
            declined=Count("id", filter=declined_q),
            overdue=Count("id", filter=overdue_q),
            pending_approval=Count("id", filter=Q(status="PENDING_APPROVAL") & ~declined_q),
            awaiting_action=Count(
                "id",
                filter=Q(status__in=("SUBMITTED", "PENDING_APPROVAL", "OPEN")) & ~declined_q,
            ),
            avg_fulfilment=Avg(
                ExpressionWrapper(
                    F("resolved_at") - F("createdAt"),
                    output_field=DurationField(),
                ),
                filter=completed_q & Q(resolved_at__isnull=False),
            ),
            **_status_counts(ServiceRequest),
        )

        first_action = []
        for created, accepted, approved, declined in requests.values_list(
            "createdAt", "accepted_at", "approved_at", "declined_at"
        ):
            moments = [m for m in (accepted, approved, declined) if m is not None]
            if moments:
                first_action.append(max((min(moments) - created).total_seconds(), 0) / 3600)

        avg_fulfilment = _hours(agg["avg_fulfilment"])
        summary = {
            "total": agg["total"],
            **_status_summary(ServiceRequest, agg),
            "pending_approval": agg["pending_approval"],
            "awaiting_action": agg["awaiting_action"],
            "completed": agg["completed"],
            "declined": agg["declined"],
            "overdue": agg["overdue"],
            "completion_rate": (
                round(agg["completed"] * 100 / (agg["total"] - agg["declined"]), 1)
                if agg["total"] - agg["declined"]
                else None
            ),
            "avg_fulfilment_hours": avg_fulfilment,
            "avg_fulfilment_days": round(avg_fulfilment / 24, 2) if avg_fulfilment is not None else None,
            "avg_first_response_hours": (
                round(sum(first_action) / len(first_action), 2) if first_action else None
            ),
        }

        services = Counter()
        categories = Counter()
        urgencies = Counter()
        for service, other, category, urgency in requests.values_list(
            "service__name", "service_other", "category", "urgency"
        ):
            services[service or (other or "").strip() or "Other"] += 1
            categories[(category or "").strip() or "Other"] += 1
            urgencies[urgency or "Not set"] += 1

        return Response(
            {
                "start": window.start.isoformat(),
                "end": window.end.isoformat(),
                "generated_at": now.isoformat(),
                "summary": summary,
                "by_campus": _breakdown(requests, "campus_id", "campus__name", "requests", code=True),
                "by_department": _breakdown(requests, "department_id", "department__name", "requests", code=True),
                "by_category": _text_breakdown(categories, "requests"),
                "by_service": _text_breakdown(services, "requests"),
                "by_urgency": _text_breakdown(urgencies, "requests"),
                "by_status": [
                    {"code": code.lower(), "label": label, "requests": agg[f"s_{code}"]}
                    for code, label in ServiceRequest.STATUS_CHOICES
                ],
                "by_month": _month_series(requests, "createdAt", window.start, window.end, "requests"),
                "coverage": _coverage(requests, "createdAt", window.start, window.end),
            }
        )


# ----------------------------------------------------------------------- lists


class EidPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 200


def _validate_choice(raw, choices, name):
    value = (raw or "").strip()
    if not value:
        return None
    valid = {code for code, _label in choices}
    if value.upper() not in valid:
        raise ValidationError(
            {name: f"Choose from: {', '.join(sorted(valid))}."}
        )
    return value.upper()


class IncidentEidSerializer(serializers.ModelSerializer):
    department = serializers.CharField(source="department.name", read_only=True, allow_null=True)
    category = serializers.CharField(source="category.name", read_only=True)
    subcategory = serializers.CharField(source="subcategory.name", read_only=True)
    campus = serializers.CharField(source="campus.name", read_only=True)
    reference = serializers.CharField(source="ticket_number", read_only=True)
    assigned = serializers.SerializerMethodField()
    overdue = serializers.SerializerMethodField()
    escalation_tier = serializers.IntegerField(read_only=True, default=None)

    class Meta:
        model = Incident
        fields = [
            "id", "reference", "title", "department", "category", "subcategory",
            "campus", "priority", "status", "source", "sla_due_at", "overdue",
            "escalation_tier", "assigned", "created_at", "resolved_at", "closed_at",
        ]

    def get_assigned(self, obj) -> bool:
        return obj.assigned_to_id is not None

    def get_overdue(self, obj) -> bool:
        return bool(
            obj.status not in DONE_STATUSES
            and obj.sla_due_at is not None
            and obj.sla_due_at < timezone.now()
            and obj.sla_paused_at is None
        )


class ServiceRequestEidSerializer(serializers.ModelSerializer):
    reference = serializers.CharField(source="ticketNumber", read_only=True)
    service = serializers.SerializerMethodField()
    department = serializers.CharField(source="department.name", read_only=True, allow_null=True)
    campus = serializers.CharField(source="campus.name", read_only=True, allow_null=True)
    assigned = serializers.SerializerMethodField()
    declined = serializers.SerializerMethodField()
    overdue = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField(source="createdAt", read_only=True)

    class Meta:
        model = ServiceRequest
        fields = [
            "id", "reference", "title", "service", "category", "department",
            "campus", "urgency", "status", "required_by", "overdue", "declined",
            "assigned", "created_at", "resolved_at", "closed_at",
        ]

    def get_service(self, obj) -> str | None:
        if obj.service_id:
            return obj.service.name
        return obj.service_other or None

    def get_assigned(self, obj) -> bool:
        return obj.assigned_to_id is not None

    def get_declined(self, obj) -> bool:
        return obj.declined_at is not None

    def get_overdue(self, obj) -> bool:
        return bool(
            obj.status not in DONE_STATUSES
            and obj.declined_at is None
            and obj.required_by is not None
            and obj.required_by < timezone.now()
        )


class WorkOrderEidSerializer(serializers.ModelSerializer):
    department = serializers.CharField(source="department.name", read_only=True)
    campus = serializers.CharField(source="campus.name", read_only=True)
    reference = serializers.CharField(source="code", read_only=True)
    ticket_reference = serializers.CharField(source="ticket_number", read_only=True)
    assigned = serializers.SerializerMethodField()
    overdue = serializers.SerializerMethodField()

    class Meta:
        model = WorkOrder
        fields = [
            "id", "reference", "title", "department", "campus", "location",
            "priority", "status", "due_date", "overdue", "ticket_reference",
            "assigned", "created_at", "started_at", "completed_at",
        ]

    def get_assigned(self, obj) -> bool:
        return obj.assigned_to_id is not None or bool(obj.assignee_name)

    def get_overdue(self, obj) -> bool:
        return bool(
            obj.status != WorkOrder.STATUS_COMPLETED
            and obj.due_date is not None
            and obj.due_date < timezone.localdate()
        )


LIST_PARAMETERS = WINDOW_PARAMETERS + [
    OpenApiParameter("page", OpenApiTypes.INT),
    OpenApiParameter("page_size", OpenApiTypes.INT, description="Default 50, maximum 200."),
]


class IncidentListView(EidView, ListAPIView):
    serializer_class = IncidentEidSerializer
    pagination_class = EidPagination

    @extend_schema(
        tags=["Executive Reports"],
        summary="Incident list",
        parameters=LIST_PARAMETERS
        + [
            OpenApiParameter("status", OpenApiTypes.STR),
            OpenApiParameter("priority", OpenApiTypes.STR, description="P1 to P4."),
        ],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        params = self.request.query_params
        window = Window(params, default_to_window=False)
        status = _validate_choice(params.get("status"), Incident.STATUS_CHOICES, "status")
        priority = _validate_choice(params.get("priority"), Incident._meta.get_field("priority").choices, "priority")
        qs = (
            Incident.objects.filter(deleted_at__isnull=True)
            .select_related("department", "category", "subcategory", "campus")
            .annotate(
                escalation_tier=Subquery(
                    IncidentSlaEscalation.objects.filter(incident_id=OuterRef("pk"))
                    .order_by("-tier")
                    .values("tier")[:1]
                )
            )
        )
        qs = window.apply(qs, "created_at")
        if status:
            qs = qs.filter(status=status)
        if priority:
            qs = qs.filter(priority=priority)
        return qs.order_by("-created_at", "-id")


class ServiceRequestListView(EidView, ListAPIView):
    serializer_class = ServiceRequestEidSerializer
    pagination_class = EidPagination

    @extend_schema(
        tags=["Executive Reports"],
        summary="Service-request list",
        parameters=LIST_PARAMETERS + [OpenApiParameter("status", OpenApiTypes.STR)],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        params = self.request.query_params
        window = Window(params, default_to_window=False)
        status = _validate_choice(params.get("status"), ServiceRequest.STATUS_CHOICES, "status")
        qs = ServiceRequest.objects.filter(
            ticket_type="SERVICE", deleted_at__isnull=True
        ).select_related("service", "department", "campus")
        qs = window.apply(qs, "createdAt")
        if status:
            qs = qs.filter(status=status)
        return qs.order_by("-createdAt", "-id")


class WorkOrderListView(EidView, ListAPIView):
    serializer_class = WorkOrderEidSerializer
    pagination_class = EidPagination

    @extend_schema(
        tags=["Executive Reports"],
        summary="Work-order list",
        parameters=LIST_PARAMETERS
        + [
            OpenApiParameter("status", OpenApiTypes.STR, description="OPEN, IN_PROGRESS or COMPLETED."),
            OpenApiParameter("priority", OpenApiTypes.STR, description="LOW, NORMAL, HIGH or URGENT."),
            OpenApiParameter("overdue", OpenApiTypes.BOOL, description="true: only overdue work orders."),
        ],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        params = self.request.query_params
        window = Window(params, default_to_window=False)
        status = _validate_choice(params.get("status"), WorkOrder.STATUS_CHOICES, "status")
        priority = _validate_choice(params.get("priority"), WorkOrder.PRIORITY_CHOICES, "priority")
        qs = WorkOrder.objects.select_related("department", "campus")
        qs = window.apply(qs, "created_at")
        if status:
            qs = qs.filter(status=status)
        if priority:
            qs = qs.filter(priority=priority)
        if (params.get("overdue") or "").lower() == "true":
            qs = qs.filter(due_date__lt=timezone.localdate()).exclude(
                status=WorkOrder.STATUS_COMPLETED
            )
        return qs.order_by("-created_at", "-id")


class ExecutiveReportEidView(EidView, APIView):
    """Whole-school executive report: the same figures an administrator sees."""

    @extend_schema(
        tags=["Executive Reports"],
        summary="Consolidated executive performance report (EID)",
        description=(
            "All campuses, no department restriction. Use the optional from "
            "and to dates (YYYY-MM-DD) to limit the period."
        ),
        parameters=[
            OpenApiParameter("from", OpenApiTypes.DATE, required=False),
            OpenApiParameter("to", OpenApiTypes.DATE, required=False),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        start, end, errors = parse_period(request.query_params)
        if errors:
            return Response(errors, status=400)
        blocks, totals = build_report(start, end, None)
        return Response(
            {
                "report": "Consolidated Executive Performance Report",
                "period": {
                    "from": start.isoformat() if start else None,
                    "to": end.isoformat() if end else None,
                },
                "campuses": blocks,
                "totals": totals,
                "comparison": compare_campuses(blocks),
            }
        )
