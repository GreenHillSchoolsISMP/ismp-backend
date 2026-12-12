"""Priority and urgency changes for Department Supervisors (DS-03)."""
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.audit import record_audit
from ismp.campus_queue import (
    ROLE_DEPARTMENT_HEAD,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import (
    Incident,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
)
from ismp.oidc_auth import ISMPBearerRequired
from ismp.sla_clock import change_priority_clock
from ismp.sla_service import change_urgency_clock
from ismp.ticket_status import (
    KIND_INCIDENT,
    KIND_SERVICE,
    UPDATED_FIELD,
    find_ticket,
)


class CanChangeTicketPriority(BasePermission):
    message = (
        "Only a Department Supervisor or Department Head can change "
        "ticket priority."
    )

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) in {
            ROLE_SUPERVISOR,
            ROLE_DEPARTMENT_HEAD,
        }


class TicketPriorityChangeSerializer(serializers.Serializer):
    value = serializers.CharField(
        allow_blank=False,
        trim_whitespace=True,
    )
    reason = serializers.CharField(
        allow_blank=False,
        trim_whitespace=True,
        max_length=2000,
    )

    def validate(self, attrs):
        value = attrs["value"]
        if not value:
            raise serializers.ValidationError(
                {"value": ["Enter a priority or urgency value."]}
            )

        kind = self.context["kind"]
        allowed_values = (
            {choice for choice, _ in Subcategory.PRIORITY_CHOICES}
            if kind == KIND_INCIDENT
            else {choice for choice, _ in ServiceRequest.URGENCY_CHOICES}
        )
        if value not in allowed_values:
            field = "priority" if kind == KIND_INCIDENT else "urgency"
            raise serializers.ValidationError(
                {
                    "value": [(
                        f"Choose a valid {field}: "
                        f"{', '.join(sorted(allowed_values))}."
                )
                    ]
                }
            )
        if not attrs["reason"]:
            raise serializers.ValidationError(
                {"reason": ["Enter a reason for this change."]}
            )
        return attrs


class TicketPriorityChangeView(APIView):
    permission_classes = [ISMPBearerRequired, CanChangeTicketPriority]

    @extend_schema(
        tags=["Tickets"],
        summary="Change ticket priority or urgency (Department Supervisor)",
        description=(
            "For incidents, `value` must be P1, P2, P3, or P4. For service "
            "requests, `value` must be LOW, MEDIUM, HIGH, or CRITICAL. "
            "Incident SLA deadlines are recalculated from the change time "
            "using the active category and priority target."
        ),
        request=TicketPriorityChangeSerializer,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(
                description="Invalid priority/urgency or missing reason."
            ),
            403: OpenApiResponse(
                description="Not a Department Supervisor."
            ),
            404: OpenApiResponse(
                description="Ticket not found in the supervisor's scope."
            ),
            409: OpenApiResponse(
                description="The ticket changed or already has this value."
            ),
        },
    )
    def patch(self, request, ticket_number):
        _, scope = get_queue_scope(request.user)
        found = find_ticket(ticket_number.strip(), scope)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        kind, ticket = found
        serializer = TicketPriorityChangeSerializer(
            data=request.data,
            context={"kind": kind},
        )
        serializer.is_valid(raise_exception=True)
        new_value = serializer.validated_data["value"]
        reason = serializer.validated_data["reason"]
        field = "priority" if kind == KIND_INCIDENT else "urgency"
        old_value = getattr(ticket, field)
        if old_value == new_value:
            return Response(
                {"detail": f"The ticket already has {field} {new_value}."},
                status=status.HTTP_409_CONFLICT,
            )

        model = Incident if kind == KIND_INCIDENT else ServiceRequest
        now = timezone.now()
        update_values = {
            field: new_value,
            UPDATED_FIELD[kind]: now,
        }
        with transaction.atomic():
            if kind == KIND_INCIDENT:
                update_values.update(
                    change_priority_clock(ticket, new_value, now)
                )
                update_values["sla_breach_at"] = None
                update_values["sla_escalation_episode"] = (
                    F("sla_escalation_episode") + 1
                )
            else:
                update_values.update(
                    change_urgency_clock(ticket, new_value, now)
                )
        
            updated = model.objects.filter(
                pk=ticket.pk,
                **{
                    field: old_value,
                    "status": ticket.status,
                    "deleted_at__isnull": True,
                },
            ).update(**update_values)
            if not updated:
                return Response(
                    {"detail": "The ticket changed while the update was in progress."},
                    status=status.HTTP_409_CONFLICT,
                )

            ticket.refresh_from_db()
            record_audit(
                kind,
                ticket,
                request.user,
                TicketAuditEntry.ACTION_PRIORITY_CHANGED,
                field=field,
                old_value=old_value,
                new_value=new_value,
                reason=reason,
            )

        return Response(
            {
                "ticket_number": (
                    ticket.ticket_number
                    if kind == KIND_INCIDENT
                    else ticket.ticketNumber
                ),
                "kind": kind,
                "field": field,
                "old_value": old_value,
                "new_value": new_value,
                "priority": ticket.priority if kind == KIND_INCIDENT else None,
                "urgency": ticket.urgency if kind == KIND_SERVICE else None,
                "sla_due_at": (
                    ticket.sla_due_at if kind == KIND_INCIDENT else None
                ),
                "last_updated": getattr(ticket, UPDATED_FIELD[kind]),
            }
        )
