"""Department Supervisor SLA escalation queue and acknowledgement API."""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.accounts import create_sla_escalation_notification
from ismp.audit import record_audit
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.escalation_email import send_in_background
from ismp.models import (
    Incident,
    IncidentSlaEscalation,
    TicketAuditEntry,
    UserProfile,
)
from ismp.oidc_auth import ISMPBearerRequired
from ismp.ticket_status import KIND_INCIDENT, find_ticket

ACTIVE_INCIDENT_STATUSES = {
    value
    for value, _ in Incident.STATUS_CHOICES
    if value not in {"RESOLVED", "CLOSED"}
}
class CanManageSlaEscalations(BasePermission):
    message = (
        "Only supervisors, department heads and administrators can "
        "manage SLA escalations."
    )

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) in {
            ROLE_SUPERVISOR,
            ROLE_DEPARTMENT_HEAD,
            ROLE_ADMINISTRATOR,
        }


def scoped_escalations(profile, scope=None):
    """Current-episode escalations of live, unresolved incidents that
    the profile's role may see.

    ``scope`` is the filter dict from :func:`get_queue_scope`. It is used, and
    the profile columns are not, whenever placements are enabled: the acting
    role decides both the tiers somebody receives and the places they receive
    them from, so a Head acting as an officer sees nothing here.
    """

    escalations = IncidentSlaEscalation.objects.filter(
        incident__deleted_at__isnull=True,
        incident__status__in=ACTIVE_INCIDENT_STATUSES,
        episode=F("incident__sla_escalation_episode"),
    )

    if access.placements_enabled():
        acting = role_for(profile.user) if profile is not None else None
        if acting == ROLE_ADMINISTRATOR:
            return escalations
        if not scope:
            return escalations.none()
        narrowed = escalations.filter(
            **{f"incident__{key}": value for key, value in scope.items()}
        )
        if acting == ROLE_DEPARTMENT_HEAD:
            # Tier 3 is the Head's tier, across every campus of the department.
            return narrowed.filter(tier__gte=3)
        if acting == ROLE_SUPERVISOR:
            return narrowed
        return escalations.none()

    if profile.role == ROLE_SUPERVISOR:
        return escalations.filter(
            incident__campus_id=profile.campus_id,
            incident__department_id=profile.department_id,
        )
    if profile.role == ROLE_DEPARTMENT_HEAD:
        # Tier 3 is the Head's tier, across every campus of the department.
        return escalations.filter(
            incident__department_id=profile.department_id,
            tier__gte=3,
        )
    return escalations  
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
    incident_campus = serializers.CharField(
        source="incident.campus.name", read_only=True
    )
    note = serializers.CharField(source="reason", read_only=True)
    escalated_by_name = serializers.SerializerMethodField()
    incident_department = serializers.SerializerMethodField()
    incident_assignee_name = serializers.SerializerMethodField()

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
            "incident_campus",
            "note",
            "escalated_by_name",
            "incident_department",
            "incident_assignee_name",
            "acknowledged_at",
            "acknowledged_by_id",
        ]

    def get_acknowledged(self, obj):
        return obj.acknowledged_at is not None

    def get_escalated_by_name(self, obj):
        user = obj.escalated_by
        if user is None:
            return ""
        profile = getattr(user, "profile", None)
        return (
            (profile.full_name if profile is not None else "")
            or user.get_username()
        )
    def get_incident_department(self, obj):
        department = obj.incident.department
        return department.name if department is not None else ""

    def get_incident_assignee_name(self, obj):
        user = obj.incident.assigned_to
        if user is None:
            return ""
        profile = getattr(user, "profile", None)
        return (
            (profile.full_name if profile is not None else "")
            or user.get_username()
        )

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
        profile, scope = get_queue_scope(request.user)
        escalations = (
            scoped_escalations(profile, scope)
            .select_related(
                "incident",
                "incident__campus",
                "incident__department",
                "incident__assigned_to",
                "incident__assigned_to__profile",
                "acknowledged_by",
            )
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
        profile, scope = get_queue_scope(request.user)
        scoped = scoped_escalations(profile, scope).filter(pk=pk)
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

# Logic For Manual escalation 

ROLE_DEFAULT_TIER = {ROLE_OFFICER: 2, ROLE_SUPERVISOR: 3}
MANUAL_EVENT = {
    2: IncidentSlaEscalation.EVENT_MANUAL_TIER2,
    3: IncidentSlaEscalation.EVENT_MANUAL_TIER3,
}


class CanEscalateTickets(BasePermission):
    message = "You are not allowed to escalate tickets."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) in {
            ROLE_OFFICER,
            ROLE_SUPERVISOR,
            ROLE_ADMINISTRATOR,
        }


class EscalateTicketSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500)
    tier = serializers.ChoiceField(choices=[2, 3], required=False)


def manual_recipients(incident, tier, exclude_user):
    """Tier 2: the supervisors of the ticket's campus and department.
    Tier 3: the department's heads and the administrators."""

    if tier == 2:
        profiles = UserProfile.objects.filter(
            role=ROLE_SUPERVISOR,
            campus_id=incident.campus_id,
            department_id=incident.department_id,
        )
    else:
        profiles = UserProfile.objects.filter(
            Q(role=ROLE_ADMINISTRATOR)
            | Q(
                role=ROLE_DEPARTMENT_HEAD,
                department_id=incident.department_id,
            )
        )
    return list(
        get_user_model()
        .objects.filter(
            pk__in=profiles.values_list("user_id", flat=True),
            is_active=True,
        )
        .exclude(pk=exclude_user.pk)
        .order_by("pk")
    )


class EscalateTicketView(APIView):
    permission_classes = [ISMPBearerRequired, CanEscalateTickets]

    @extend_schema(
        tags=["SLA Escalations"],
        summary="Manually escalate an incident to Tier 2 or Tier 3",
        request=EscalateTicketSerializer,
        responses={
            201: SlaEscalationSerializer,
            400: OpenApiResponse(description="Missing reason or tier."),
            404: OpenApiResponse(description="Ticket not found in scope."),
            409: OpenApiResponse(
                description="Ticket closed or already escalated."
            ),
        },
    )
    def post(self, request, ticket_number):
        profile, scope = get_queue_scope(request.user)

        serializer = EscalateTicketSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"].strip()

        if role_for(request.user) == ROLE_ADMINISTRATOR:
            tier = serializer.validated_data.get("tier")
            if tier is None:
                return Response(
                    {"tier": ["Choose tier 2 or 3."]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            # Officers escalate to Tier 2, supervisors to Tier 3.
            tier = ROLE_DEFAULT_TIER.get(role_for(request.user) or profile.role)
            if tier is None:
                return Response(
                    {"detail": "Your role cannot escalate tickets."},
                    status=status.HTTP_403_FORBIDDEN,
                )

        found = find_ticket(ticket_number, scope)
        if found is None or found[0] != KIND_INCIDENT:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        _, incident = found

        if incident.status not in ACTIVE_INCIDENT_STATUSES:
            return Response(
                {"detail": "Resolved or closed tickets cannot be escalated."},
                status=status.HTTP_409_CONFLICT,
            )

        with transaction.atomic():
            escalation, created = IncidentSlaEscalation.objects.get_or_create(
                incident=incident,
                episode=incident.sla_escalation_episode,
                event_type=MANUAL_EVENT[tier],
                defaults={"reason": reason, "escalated_by": request.user},
            )
            if not created:
                return Response(
                    {
                        "detail": (
                            f"This ticket has already been escalated "
                            f"to Tier {tier}."
                        )
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            recipients = manual_recipients(incident, tier, request.user)
            for user in recipients:
                create_sla_escalation_notification(user, escalation)
            escalation.notifications_sent_at = timezone.now()
            escalation.save(update_fields=["notifications_sent_at"])
            recipient_ids = [user.pk for user in recipients]
            transaction.on_commit(
                lambda: send_in_background(escalation.pk, recipient_ids)
            )

        return Response(
            SlaEscalationSerializer(escalation).data,
            status=status.HTTP_201_CREATED,
        )
