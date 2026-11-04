"""Department Supervisor SLA escalation queue and acknowledgement API."""

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.oidc_auth import ISMPBearerRequired
from ismp.audit import record_audit
from ismp.campus_queue import ROLE_SUPERVISOR, get_queue_scope
from ismp.models import Incident, IncidentSlaEscalation, TicketAuditEntry
from ismp.ticket_status import KIND_INCIDENT

ACTIVE_INCIDENT_STATUSES = {
    value
    for value, _ in Incident.STATUS_CHOICES
    if value not in {"RESOLVED", "CLOSED"}
}


class CanManageSlaEscalations(BasePermission):
    message = "Only a Department Supervisor can manage SLA escalations."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and scope[0].role == ROLE_SUPERVISOR


class SlaEscalationSerializer(serializers.ModelSerializer):
    incident_ticket_number = serializers.CharField(
        source="incident.ticket_number",
        read_only=True,
    )
    incident_title = serializers.CharField(
        source="incident.title",
        read_only=True,
    )
    incident_status = serializers.CharField(
        source="incident.status",
        read_only=True,
    )
    sla_due_at = serializers.DateTimeField(
        source="incident.sla_due_at",
        read_only=True,
    )
    acknowledged = serializers.SerializerMethodField()
    reason = serializers.CharField(
        source="get_event_type_display",
        read_only=True,
    )
    acknowledged_by_id = serializers.IntegerField(
        read_only=True,
        allow_null=True,
    )

    class Meta:
        model = IncidentSlaEscalation
        fields = [
            "id",
            "incident_ticket_number",
            "incident_title",
            "event_type",
            "reason",
            "tier",
            "episode",
            "created_at",
            "notifications_sent_at",
            "sla_due_at",
            "incident_status",
            "acknowledged",
            "acknowledged_at",
            "acknowledged_by_id",
        ]

    def get_acknowledged(self, obj):
        return obj.acknowledged_at is not None


class SlaEscalationPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100


class SlaEscalationAcknowledgeResponseSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    incident_ticket_number = serializers.CharField()
    event_type = serializers.ChoiceField(
        choices=IncidentSlaEscalation.EVENT_CHOICES,
    )
    reason = serializers.CharField()
    tier = serializers.IntegerField()
    acknowledged = serializers.BooleanField()
    acknowledged_at = serializers.DateTimeField()
    acknowledged_by_id = serializers.IntegerField()


class SlaEscalationQueueView(APIView):
    permission_classes = [ISMPBearerRequired, CanManageSlaEscalations]

    @extend_schema(
        tags=["SLA Escalations"],
        summary="List active SLA escalation events in the supervisor's scope",
        responses={200: SlaEscalationSerializer(many=True)},
    )
    def get(self, request):
        profile, _ = get_queue_scope(request.user)
        escalations = (
            IncidentSlaEscalation.objects.filter(
                incident__campus_id=profile.campus_id,
                incident__department_id=profile.department_id,
                incident__deleted_at__isnull=True,
                incident__status__in=ACTIVE_INCIDENT_STATUSES,
                episode=F("incident__sla_escalation_episode"),
            )
            .select_related("incident", "acknowledged_by")
            .order_by("-created_at", "-id")
        )
        paginator = SlaEscalationPagination()
        page = paginator.paginate_queryset(escalations, request, view=self)
        return paginator.get_paginated_response(
            SlaEscalationSerializer(page, many=True).data
        )


class SlaEscalationAcknowledgeView(APIView):
    permission_classes = [ISMPBearerRequired, CanManageSlaEscalations]

    @extend_schema(
        tags=["SLA Escalations"],
        summary="Acknowledge an SLA escalation event",
        request=None,
        responses={
            200: SlaEscalationAcknowledgeResponseSerializer,
            403: OpenApiResponse(
                description="Not a Department Supervisor."
            ),
            404: OpenApiResponse(
                description="Escalation not found in the supervisor's scope."
            ),
            409: OpenApiResponse(
                description="This escalation has already been acknowledged."
            ),
        },
    )
    def post(self, request, pk):
        profile, _ = get_queue_scope(request.user)
        scoped = IncidentSlaEscalation.objects.filter(
            pk=pk,
            incident__campus_id=profile.campus_id,
            incident__department_id=profile.department_id,
            incident__deleted_at__isnull=True,
            incident__status__in=ACTIVE_INCIDENT_STATUSES,
            episode=F("incident__sla_escalation_episode"),
        )
        now = timezone.now()
        with transaction.atomic():
            acknowledged = scoped.filter(
                acknowledged_at__isnull=True
            ).update(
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

            escalation = scoped.select_related("incident").get()
            record_audit(
                KIND_INCIDENT,
                escalation.incident,
                request.user,
                TicketAuditEntry.ACTION_SLA_ESCALATION_ACKNOWLEDGED,
                field="sla_escalation",
                old_value="unacknowledged",
                new_value="acknowledged",
                reason=(
                    f"{escalation.event_type} escalation "
                    f"#{escalation.pk}, episode {escalation.episode}"
                ),
            )

        return Response(
            {
                "id": escalation.pk,
                "incident_ticket_number": escalation.incident.ticket_number,
                "event_type": escalation.event_type,
                "reason": escalation.get_event_type_display(),
                "tier": escalation.tier,
                "acknowledged": True,
                "acknowledged_at": now,
                "acknowledged_by_id": request.user.pk,
            }
        )
