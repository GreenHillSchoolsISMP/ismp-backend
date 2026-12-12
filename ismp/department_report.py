"""Campus- and department-scoped operational reports for supervisors."""

from django.db.models import Count, F, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    inline_serializer,
)
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.oidc_auth import ISMPBearerRequired
from ismp.campus_queue import ROLE_SUPERVISOR, get_queue_scope, role_for
from ismp.executive_report import parse_period, period_filter
from ismp.models import Incident, ServiceRequest


ITEM_TYPES = {"all", "incident", "service_request"}
TERMINAL_INCIDENT_STATUSES = {"RESOLVED", "CLOSED"}


class CanViewDepartmentReport(BasePermission):
    message = (
        "Only a Department Supervisor with campus and department scope "
        "can view this report."
    )

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) == ROLE_SUPERVISOR


class StatusCountSerializer(serializers.Serializer):
    status = serializers.CharField()
    label = serializers.CharField()
    count = serializers.IntegerField()


class CategoryCountSerializer(serializers.Serializer):
    category = serializers.CharField()
    count = serializers.IntegerField()


class TechnicianCountSerializer(serializers.Serializer):
    technician_id = serializers.IntegerField(allow_null=True)
    technician_name = serializers.CharField()
    count = serializers.IntegerField()


class SlaComplianceSerializer(serializers.Serializer):
    met = serializers.IntegerField()
    breached = serializers.IntegerField()
    pending = serializers.IntegerField()
    not_measured = serializers.IntegerField()
    compliance_rate = serializers.FloatField(allow_null=True)


class ItemStatisticsSerializer(serializers.Serializer):
    total = serializers.IntegerField()
    by_status = StatusCountSerializer(many=True)
    by_category = CategoryCountSerializer(many=True)
    by_technician = TechnicianCountSerializer(many=True)
    sla = SlaComplianceSerializer(allow_null=True)


class DepartmentReportSummarySerializer(serializers.Serializer):
    incidents = serializers.IntegerField(allow_null=True)
    service_requests = serializers.IntegerField(allow_null=True)
    total = serializers.IntegerField()


ReportPeriodSerializer = inline_serializer(
    name="DepartmentReportPeriod",
    fields={
        "from": serializers.DateField(allow_null=True),
        "to": serializers.DateField(allow_null=True),
    },
)


class DepartmentReportSerializer(serializers.Serializer):
    report = serializers.CharField()
    period = ReportPeriodSerializer
    item_type = serializers.ChoiceField(choices=sorted(ITEM_TYPES))
    summary = DepartmentReportSummarySerializer()
    incidents = ItemStatisticsSerializer(allow_null=True)
    service_requests = ItemStatisticsSerializer(allow_null=True)


def _base_queryset(model, scope, date_field, start, end, **extra):
    """The report's rows: the department scope, and nothing wider.

    ``scope`` is the filter dict from :func:`get_queue_scope`, which names
    ``campus_id`` and ``department_id`` in both authorization worlds. Reading it
    here means the report follows the acting role's placements instead of the
    two profile columns, which would be stale the moment somebody switched role.
    """

    return model.objects.filter(
        deleted_at__isnull=True,
        **scope,
        **extra,
        **period_filter(date_field, start, end),
    )


def _status_totals(queryset, choices):
    counts = {
        row["status"]: row["total"]
        for row in queryset.order_by()
        .values("status")
        .annotate(total=Count("pk"))
    }
    known_statuses = {value for value, _ in choices}
    rows = [
        {"status": value, "label": label, "count": counts.get(value, 0)}
        for value, label in choices
    ]
    rows.extend(
        {"status": value, "label": value, "count": counts[value]}
        for value in sorted(counts.keys() - known_statuses)
    )
    return rows


def _category_totals(queryset, field):
    rows = (
        queryset.order_by()
        .values(field)
        .annotate(total=Count("pk"))
        .order_by(field)
    )
    return [
        {"category": row[field], "count": row["total"]}
        for row in rows
    ]


def _technician_totals(queryset):
    rows = (
        queryset.order_by()
        .values(
            "assigned_to_id",
            "assigned_to__username",
            "assigned_to__profile__full_name",
        )
        .annotate(total=Count("pk"))
        .order_by(F("assigned_to_id").asc(nulls_first=True))
    )
    return [
        {
            "technician_id": row["assigned_to_id"],
            "technician_name": (
                row["assigned_to__profile__full_name"]
                or row["assigned_to__username"]
                or "Unassigned"
            ),
            "count": row["total"],
        }
        for row in rows
    ]


def _incident_sla_totals(queryset):
    active_statuses = [
        value
        for value, _ in Incident.STATUS_CHOICES
        if value not in TERMINAL_INCIDENT_STATUSES
    ]
    now = timezone.now()
    counts = queryset.aggregate(
        met=Count(
            "pk",
            filter=Q(
                sla_due_at__isnull=False,
                resolved_at__isnull=False,
                resolved_at__lte=F("sla_due_at"),
            ),
        ),
        breached=Count(
            "pk",
            filter=Q(
                sla_due_at__isnull=False,
                resolved_at__gt=F("sla_due_at"),
            )
            | Q(
                sla_due_at__isnull=False,
                resolved_at__isnull=True,
                status__in=active_statuses,
                sla_paused_at__isnull=True,
                sla_due_at__lt=now,
            ),
        ),
        pending=Count(
            "pk",
            filter=Q(
                sla_due_at__isnull=False,
                resolved_at__isnull=True,
                status__in=active_statuses,
                sla_paused_at__isnull=True,
                sla_due_at__gte=now,
            )
            | Q(
                sla_due_at__isnull=False,
                resolved_at__isnull=True,
                status__in=active_statuses,
                sla_paused_at__isnull=False,
            ),
        ),
        not_measured=Count(
            "pk",
            filter=Q(sla_due_at__isnull=True)
            | Q(
                sla_due_at__isnull=False,
                resolved_at__isnull=True,
                status__in=TERMINAL_INCIDENT_STATUSES,
            ),
        ),
    )
    measured = counts["met"] + counts["breached"]
    counts["compliance_rate"] = (
        round(counts["met"] * 100 / measured, 1) if measured else None
    )
    return counts


def _item_statistics(queryset, status_choices, category_field, sla=None):
    by_status = _status_totals(queryset, status_choices)
    return {
        "total": sum(row["count"] for row in by_status),
        "by_status": by_status,
        "by_category": _category_totals(queryset, category_field),
        "by_technician": _technician_totals(queryset),
        "sla": sla,
    }


class DepartmentReportView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewDepartmentReport]

    @extend_schema(
        tags=["Department Reports"],
        summary="Department Supervisor campus report",
        description=(
            "Returns statistics for Incidents and Service Requests in the "
            "authenticated supervisor's campus and department. Date filters "
            "apply to record creation dates. Incident SLA is measured from "
            "sla_due_at and resolved_at; ServiceRequests have no SLA metric."
        ),
        parameters=[
            OpenApiParameter(
                "from",
                OpenApiTypes.DATE,
                description="First creation date to include (YYYY-MM-DD).",
            ),
            OpenApiParameter(
                "to",
                OpenApiTypes.DATE,
                description="Last creation date to include (YYYY-MM-DD).",
            ),
            OpenApiParameter(
                "item_type",
                OpenApiTypes.STR,
                description=(
                    "Select incident, service_request, or all. Defaults to all."
                ),
                enum=sorted(ITEM_TYPES),
            ),
        ],
        responses={
            200: DepartmentReportSerializer,
            400: OpenApiResponse(
                description="Invalid item_type or date range."
            ),
            403: OpenApiResponse(
                description="User is not a scoped Department Supervisor."
            ),
        },
    )
    def get(self, request):
        _profile, scope = get_queue_scope(request.user)
        start, end, errors = parse_period(request.query_params)
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        item_type = (request.query_params.get("item_type") or "all").strip()
        if not item_type:
            item_type = "all"
        if item_type not in ITEM_TYPES:
            return Response(
                {
                    "item_type": (
                        "Choose incident, service_request, or all."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        incidents = None
        service_requests = None
        incident_queryset = None
        service_request_queryset = None

        if item_type in {"all", "incident"}:
            incident_queryset = _base_queryset(
                Incident,
                scope,
                "created_at",
                start,
                end,
            )
            incidents = _item_statistics(
                incident_queryset,
                Incident.STATUS_CHOICES,
                "category__name",
                _incident_sla_totals(incident_queryset),
            )

        if item_type in {"all", "service_request"}:
            service_request_queryset = _base_queryset(
                ServiceRequest,
                scope,
                "createdAt",
                start,
                end,
                ticket_type="SERVICE",
            )
            service_requests = _item_statistics(
                service_request_queryset,
                ServiceRequest.STATUS_CHOICES,
                "category",
            )

        incident_total = incidents["total"] if incidents is not None else None
        service_request_total = (
            service_requests["total"] if service_requests is not None else None
        )
        total = (incident_total or 0) + (service_request_total or 0)

        return Response(
            {
                "report": "Department Operational Report",
                "period": {
                    "from": start.isoformat() if start else None,
                    "to": end.isoformat() if end else None,
                },
                "item_type": item_type,
                "summary": {
                    "incidents": incident_total,
                    "service_requests": service_request_total,
                    "total": total,
                },
                "incidents": incidents,
                "service_requests": service_requests,
            }
        )
