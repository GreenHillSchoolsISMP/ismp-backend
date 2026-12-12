"""Supervisor queue and acknowledgement for service request escalations."""

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.audit import record_audit
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import ServiceRequestEscalation, TicketAuditEntry
from ismp.oidc_auth import ISMPBearerRequired
from ismp.sla_escalations import CanManageSlaEscalations, SlaEscalationPagination
from ismp.ticket_status import KIND_SERVICE

CLOSED_STATUSES = ("RESOLVED", "CLOSED")


def scoped_service_escalations(profile, scope=None):
    """Current-spell escalations of open service requests the caller may see.

    Supervisors see their own campus and department, administrators see
    everything. Department Heads receive Tier 3 only, and an unpicked
    request is a Tier 2 matter, so they see none.

    ``scope`` is the filter dict from :func:`get_queue_scope`. It is used, and
    ``profile`` is not, whenever placements are enabled: the acting role decides
    both what the person may see and where, so a Supervisor currently working as
    an Action Officer sees nothing here even though their profile still says
    Supervisor.
    """

    escalations = ServiceRequestEscalation.objects.filter(
        service_request__deleted_at__isnull=True,
        unpicked_episode=F("service_request__unpicked_episode"),
    ).exclude(service_request__status__in=CLOSED_STATUSES)

    if access.placements_enabled():
        acting = role_for(profile.user) if profile is not None else None
        if acting == ROLE_ADMINISTRATOR:
            return escalations
        if acting != ROLE_SUPERVISOR or not scope:
            return escalations.none()
        return escalations.filter(
            **{
                f"service_request__{key}": value
                for key, value in scope.items()
            }
        )

    if profile.role == ROLE_SUPERVISOR:
        return escalations.filter(
            service_request__campus_id=profile.campus_id,
            service_request__department_id=profile.department_id,
        )
    if profile.role == ROLE_ADMINISTRATOR:
        return escalations
    return escalations.none()


class ServiceEscalationSerializer(serializers.ModelSerializer):
    ticket_number = serializers.CharField(
        source="service_request.ticketNumber", read_only=True
    )
    title = serializers.CharField(source="service_request.title", read_only=True)
    status = serializers.CharField(source="service_request.status", read_only=True)
    campus = serializers.CharField(
        source="service_request.campus.name", read_only=True, default=""
    )
    department = serializers.CharField(
        source="service_request.department.name", read_only=True, default=""
    )
    unpicked_since = serializers.DateTimeField(
        source="service_request.unpicked_since", read_only=True
    )
    assignee_name = serializers.SerializerMethodField()
    acknowledged = serializers.SerializerMethodField()
    acknowledged_by_id = serializers.IntegerField(read_only=True, allow_null=True)

    class Meta:
        model = ServiceRequestEscalation
        fields = [
            "id",
            "ticket_number",
            "title",
            "status",
            "campus",
            "department",
            "assignee_name",
            "unpicked_since",
            "unpicked_episode",
            "created_at",
            "notifications_sent_at",
            "acknowledged",
            "acknowledged_at",
            "acknowledged_by_id",
        ]

    def get_assignee_name(self, obj):
        user = obj.service_request.assigned_to
        if user is None:
            return ""
        profile = getattr(user, "profile", None)
        return (
            (profile.full_name if profile is not None else "")
            or user.get_username()
        )

    def get_acknowledged(self, obj):
        return obj.acknowledged_at is not None


class ServiceEscalationQueueView(APIView):
    permission_classes = [ISMPBearerRequired, CanManageSlaEscalations]

    @extend_schema(
        tags=["SLA Escalations"],
        summary="List service requests nobody picked up in time",
        responses={200: ServiceEscalationSerializer(many=True)},
    )
    def get(self, request):
        profile, scope = get_queue_scope(request.user)
        escalations = (
            scoped_service_escalations(profile, scope)
            .select_related(
                "service_request",
                "service_request__campus",
                "service_request__department",
                "service_request__assigned_to",
                "service_request__assigned_to__profile",
            )
            .order_by("-created_at", "-id")
        )
        paginator = SlaEscalationPagination()
        page = paginator.paginate_queryset(escalations, request, view=self)
        return paginator.get_paginated_response(
            ServiceEscalationSerializer(page, many=True).data
        )


class ServiceEscalationAcknowledgeView(APIView):
    permission_classes = [ISMPBearerRequired, CanManageSlaEscalations]

    @extend_schema(
        tags=["SLA Escalations"],
        summary="Acknowledge a service request escalation",
        request=None,
        responses={
            200: ServiceEscalationSerializer,
            404: OpenApiResponse(description="Escalation not found in scope."),
            409: OpenApiResponse(description="Already acknowledged."),
        },
    )
    def post(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        scoped = scoped_service_escalations(profile, scope).filter(pk=pk)
        now = timezone.now()
        with transaction.atomic():
            acknowledged = scoped.filter(acknowledged_at__isnull=True).update(
                acknowledged_at=now,
                acknowledged_by=request.user,
                notifications_sent_at=now,
            )
            if not acknowledged:
                if not scoped.exists():
                    return Response(
                        {"detail": "Escalation not found."},
                        status=status.HTTP_404_NOT_FOUND,
                    )
                return Response(
                    {"detail": "This escalation has already been acknowledged."},
                    status=status.HTTP_409_CONFLICT,
                )
            escalation = scoped.select_related("service_request").get()
            record_audit(
                KIND_SERVICE,
                escalation.service_request,
                request.user,
                TicketAuditEntry.ACTION_SLA_ESCALATION_ACKNOWLEDGED,
                field="sla_escalation",
                old_value="unacknowledged",
                new_value="acknowledged",
                reason=(
                    f"UNPICKED service escalation #{escalation.pk}, "
                    f"spell {escalation.unpicked_episode}"
                ),
            )
        return Response(ServiceEscalationSerializer(escalation).data)
