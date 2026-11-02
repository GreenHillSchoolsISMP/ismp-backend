"""Capital procurement approvals (DH-04, Level 4).

Capital (high-value) purchase requisitions need Level 4 sign-off. This
module lists them across all campuses for Administrators. Approving and
rejecting them is added in later steps.
"""

from django.core.exceptions import ObjectDoesNotExist
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_field,
)
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.oidc_auth import ISMPBearerRequired
from ismp.campus_queue import ROLE_ADMINISTRATOR
from ismp.models import PurchaseRequisition
from ismp.requisitions import display_name

DEFAULT_STATUSES = (
    PurchaseRequisition.STATUS_PENDING,
    PurchaseRequisition.STATUS_PENDING_EXECUTIVE,
)
ALL_STATUSES = {value for value, _ in PurchaseRequisition.STATUS_CHOICES}


class IsAdministrator(BasePermission):
    message = "Only an Administrator can review capital procurements."

    def has_permission(self, request, view):
        user = request.user
        if user is None or not user.is_authenticated:
            return False
        try:
            return user.profile.role == ROLE_ADMINISTRATOR
        except ObjectDoesNotExist:
            return False


def ticket_of(requisition):
    return requisition.incident or requisition.service_request


class CapitalRequisitionSerializer(serializers.ModelSerializer):
    ticket_number = serializers.SerializerMethodField()
    ticket_title = serializers.SerializerMethodField()
    campus_name = serializers.CharField(source="campus.name", read_only=True)
    department_name = serializers.CharField(
        source="department.name", read_only=True
    )
    status_label = serializers.SerializerMethodField()
    requested_by_name = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseRequisition
        fields = [
            "id",
            "ticket_number",
            "ticket_title",
            "campus",
            "campus_name",
            "department_name",
            "item",
            "quantity",
            "estimated_cost",
            "justification",
            "status",
            "status_label",
            "requested_by_name",
            "created_at",
            "executive_decided_at",
            "executive_reason",
        ]

    @extend_schema_field(serializers.CharField())
    def get_ticket_number(self, obj):
        ticket = ticket_of(obj)
        return getattr(ticket, "ticket_number", None) or getattr(
            ticket, "ticketNumber", ""
        )

    @extend_schema_field(serializers.CharField())
    def get_ticket_title(self, obj):
        return getattr(ticket_of(obj), "title", "") or ""

    @extend_schema_field(serializers.CharField())
    def get_status_label(self, obj):
        return obj.get_status_display()

    @extend_schema_field(serializers.CharField())
    def get_requested_by_name(self, obj):
        return display_name(obj.requested_by)


def parse_filters(query_params):
    """Read the optional status and campus filters.

    Returns ``(statuses, campus_id, errors)``.
    """
    errors = {}

    raw_status = (query_params.get("status") or "").strip()
    if not raw_status:
        statuses = set(DEFAULT_STATUSES)
    elif raw_status.lower() == "all":
        statuses = set(ALL_STATUSES)
    else:
        statuses = {part.strip() for part in raw_status.split(",") if part.strip()}
        unknown = statuses - ALL_STATUSES
        if unknown or not statuses:
            errors["status"] = (
                "Use all, or a comma-separated list of: "
                + ", ".join(sorted(ALL_STATUSES))
                + "."
            )

    campus_id = None
    raw_campus = (query_params.get("campus") or "").strip()
    if raw_campus:
        if raw_campus.isdigit():
            campus_id = int(raw_campus)
        else:
            errors["campus"] = "Campus must be a valid campus ID."

    return statuses, campus_id, errors


class CapitalRequisitionListView(APIView):
    permission_classes = [ISMPBearerRequired, IsAdministrator]

    @extend_schema(
        tags=["Tickets"],
        summary="List capital procurement requests from all campuses",
        description=(
            "Administrator only (Level 4). Lists capital purchase "
            "requisitions across every campus, oldest first. By default "
            "only undecided ones are shown."
        ),
        parameters=[
            OpenApiParameter(
                "status",
                OpenApiTypes.STR,
                description=(
                    "Comma-separated statuses, or all. Default: "
                    "PENDING_APPROVAL,PENDING_EXECUTIVE."
                ),
            ),
            OpenApiParameter(
                "campus",
                OpenApiTypes.INT,
                description="Only requests from this campus ID.",
            ),
        ],
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(description="Invalid status or campus."),
            403: OpenApiResponse(
                description="Only an Administrator can review capital procurements."
            ),
        },
    )
    def get(self, request):
        statuses, campus_id, errors = parse_filters(request.query_params)
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        requisitions = PurchaseRequisition.objects.filter(
            is_capital=True, status__in=statuses
        ).select_related(
            "incident",
            "service_request",
            "campus",
            "department",
            "requested_by__profile",
        )
        if campus_id is not None:
            requisitions = requisitions.filter(campus_id=campus_id)
        requisitions = requisitions.order_by("created_at", "id")

        data = CapitalRequisitionSerializer(requisitions, many=True).data
        return Response({"count": len(data), "results": data})
