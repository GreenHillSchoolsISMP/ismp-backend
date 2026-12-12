"""Resolver availability.

GET   technician/availability/ shows the signed-in officer's availability,
      ticket cap and active ticket count.
PATCH technician/availability/ marks the officer available or unavailable.

Availability only governs automatic assignment: an unavailable officer, or
one at their cap, can still pick a ticket by hand. Going unavailable returns
the officer's tickets that are not yet accepted or started to the unassigned
queue, suggested for the officers of that campus and department.
"""

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.oidc_auth import ISMPBearerRequired
from ismp.audit import record_audit
from ismp.auto_assignment import (
    active_ticket_counts,
    model_for,
    notify_suggested,
    pool_profiles,
    ticket_number,
)
from ismp.models import (
    Incident,
    ResolverAvailability,
    ServiceRequest,
    TicketAuditEntry,
)
from ismp.suggestions import set_suggested
from ismp.campus_queue import ROLE_OFFICER, get_queue_scope, role_for
from ismp.ticket_assignment import NOT_STARTED_STATUSES, CanAssignTickets
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE, UPDATED_FIELD

RETURN_REASON = "Resolver became unavailable."
RETURNED_ROUTING_REASON = (
    "Returned to the queue because the assigned officer became unavailable. "
    "It is suggested for the officers at this campus and department."
)


class CanSetAvailability(CanAssignTickets):
    """Availability is for the officers in the auto-assignment rotation only,
    even though supervisors and administrators may also pick up tickets."""

    message = "Only an Action Officer can set availability."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) == ROLE_OFFICER


class AvailabilityUpdateSerializer(serializers.Serializer):
    is_available = serializers.BooleanField()


def _state(user):
    row = ResolverAvailability.objects.filter(user=user).first()
    counts = active_ticket_counts([user.pk])
    return {
        "is_available": row.is_available if row is not None else True,
        "ticket_cap": row.ticket_cap if row is not None else None,
        "active_ticket_count": counts[user.pk],
    }


def return_unaccepted_tickets(user):
    """Return the user's unaccepted, not-started tickets to the queue.

    Covers tickets tagged by the system and tickets a supervisor assigned.
    Accepted and in-progress tickets stay with the officer. Returns the
    numbers of the tickets that were returned.
    """
    profile = getattr(user, "profile", None)
    name = (
        profile.full_name if profile is not None else ""
    ) or user.get_username()
    now = timezone.now()
    returned = []

    sources = (
        (KIND_INCIDENT, Incident.objects.all()),
        (KIND_SERVICE, ServiceRequest.objects.filter(ticket_type="SERVICE")),
    )
    for kind, queryset in sources:
        tickets = list(
            queryset.filter(
                assigned_to=user,
                accepted_at__isnull=True,
                status__in=NOT_STARTED_STATUSES,
                deleted_at__isnull=True,
            )
        )
        for ticket in tickets:
            # Matches only while the ticket is still unaccepted and not
            # started, so a concurrent accept always wins.
            update_fields = {
                "assigned_to": None,
                "auto_assigned": False,
                "routing_reason": RETURNED_ROUTING_REASON,
                UPDATED_FIELD[kind]: now,
            }
            if kind == KIND_INCIDENT:
                update_fields.update(
                    unpicked_since=now,
                    unpicked_episode=F("unpicked_episode") + 1,
                    sla_escalation_episode=F("sla_escalation_episode") + 1,
                )
            else:
                update_fields.update(
                    unpicked_since=now,
                    unpicked_episode=F("unpicked_episode") + 1,
                )
            updated = (
                model_for(kind)
                .objects.filter(
                    pk=ticket.pk,
                    assigned_to=user,
                    accepted_at__isnull=True,
                    status__in=NOT_STARTED_STATUSES,
                    deleted_at__isnull=True,
                )
                .update(**update_fields)
            )
            if not updated:
                continue

            ticket.refresh_from_db()
            pool = list(pool_profiles(ticket))
            set_suggested(ticket, [p.user_id for p in pool])
            record_audit(
                kind,
                ticket,
                user,
                TicketAuditEntry.ACTION_RETURNED_TO_QUEUE,
                field="assigned_to",
                old_value=user.get_username(),
                new_value="",
                reason=RETURN_REASON,
            )
            notify_suggested(
                kind,
                ticket,
                [p for p in pool if p.user_id != user.pk],
                f"was returned to the queue because {name} is now "
                "unavailable.",
            )
            returned.append(ticket_number(kind, ticket))

    return returned


class ResolverAvailabilityView(APIView):
    permission_classes = [ISMPBearerRequired, CanSetAvailability]

    @extend_schema(
        tags=["Tickets"],
        summary="Show my availability (Action Officer)",
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="Not an Action Officer."),
        },
    )
    def get(self, request):
        return Response(_state(request.user))

    @extend_schema(
        tags=["Tickets"],
        summary="Mark myself available or unavailable (Action Officer)",
        request=AvailabilityUpdateSerializer,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(description="is_available is missing or invalid."),
            403: OpenApiResponse(description="Not an Action Officer."),
        },
    )
    def patch(self, request):
        serializer = AvailabilityUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        wanted = serializer.validated_data["is_available"]

        with transaction.atomic():
            row, _ = ResolverAvailability.objects.select_for_update().get_or_create(
                user=request.user
            )
            was_available = row.is_available
            if row.is_available != wanted:
                row.is_available = wanted
                row.save(update_fields=["is_available", "updated_at"])
            returned = (
                return_unaccepted_tickets(request.user)
                if was_available and not wanted
                else []
            )

        return Response(
            {**_state(request.user), "returned_ticket_numbers": returned}
        )