"""Ticket status updates for Campus Action Officers (CA-03).

PATCH technician/tickets/<ticket_number>/status/ moves an incident or service
request to In Progress, Pending Parts or Resolved. Like the queue (CA-01), it
uses ``request.user`` and the role, campus and department on the officer's
UserProfile: an officer can only update tickets they could see in their queue.
"""

from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.accounts import create_status_notification, get_default_user
from ismp.audit import (
    MAX_HOLD_REASON_LENGTH,
    record_audit,
    record_status_change,
    validate_status_transition_reason,
)
from ismp.campus_queue import ROLE_OFFICER, get_queue_scope
from ismp.models import (
    Incident,
    Notification,
    ServiceRequest,
    SLATarget,
    TicketAuditEntry,
    UserProfile,
)

# Widen this set if supervisors or administrators should update tickets too.
STATUS_UPDATE_ROLES = {ROLE_OFFICER}

RESOLVED = "RESOLVED"
STATUS_LABELS = {
    "IN_PROGRESS": "In Progress",
    "PENDING_PARTS": "Pending Parts",
    RESOLVED: "Resolved",
}

# Current statuses an officer cannot move a ticket out of.
LOCKED_STATUSES = {
    "CLOSED": "A closed ticket can no longer be updated.",
    "PENDING_APPROVAL": "This request is still waiting for approval.",
}

KIND_INCIDENT = "incident"
KIND_SERVICE = "service"
UPDATED_FIELD = {KIND_INCIDENT: "updated_at", KIND_SERVICE: "updatedAt"}
MAX_SUMMARY_LENGTH = 2000


class CanUpdateTicketStatus(BasePermission):
    message = "Only a Campus Action Officer can update ticket status."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and scope[0].role in STATUS_UPDATE_ROLES


class TicketStatusUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=list(STATUS_LABELS.items()),
        error_messages={
            "invalid_choice": (
                "Status must be one of: In Progress, Pending Parts, Resolved."
            )
        },
    )
    resolution_summary = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=MAX_SUMMARY_LENGTH,
    )
    hold_reason = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=MAX_HOLD_REASON_LENGTH,
        trim_whitespace=True,
    )

    def validate(self, attrs):
        summary = attrs.get("resolution_summary", "")
        hold_reason = attrs.get("hold_reason", "")
        if hold_reason and attrs["status"] != "PENDING_PARTS":
            raise serializers.ValidationError(
                {
                    "hold_reason": [
                        "A hold reason can only be provided when putting "
                        "the ticket on hold."
                    ]
                }
            )
        if self.context.get("hold_reason_required", True):
            try:
                attrs["hold_reason"] = validate_status_transition_reason(
                    self.context.get("old_status"),
                    attrs["status"],
                    hold_reason,
                )
            except ValueError as error:
                raise serializers.ValidationError(
                    {"hold_reason": [str(error)]}
                ) from error
        else:
            attrs["hold_reason"] = ""
        if attrs["status"] == RESOLVED and not summary:
            raise serializers.ValidationError(
                {
                    "resolution_summary": [
                        (
                        "Enter a resolution summary before resolving "
                        "this ticket."
                     )
                    ]
                }
            )
        attrs["resolution_summary"] = summary
        return attrs


def find_ticket(ticket_number, scope):
    """Return ``(kind, ticket)`` inside the officer's scope, or ``None``.

    The prefix says which table to search, as in ``track_ticket``; binned
    tickets and legacy incident-type service rows are never updatable.
    """

    prefix = ticket_number.upper()

    if not prefix.startswith("REQ-"):
        incident = Incident.objects.filter(
            ticket_number=ticket_number, deleted_at__isnull=True, **scope
        ).first()
        if incident is not None:
            return KIND_INCIDENT, incident

    if not prefix.startswith("INC-"):
        ticket = ServiceRequest.objects.filter(
            ticketNumber=ticket_number,
            ticket_type="SERVICE",
            deleted_at__isnull=True,
            **scope,
        ).first()
        if ticket is not None:
            return KIND_SERVICE, ticket

    return None


def notify_requester(kind, ticket, new_status, summary):
    """Send the requester an in-app notification about the new status."""

    # Anonymous submissions belong to the shared demo account, matching how
    # the submission notification is addressed.
    owner = ticket.requester or get_default_user()

    wants_updates = (
        UserProfile.objects.filter(user=owner)
        .values_list("notify_ticket_updates", flat=True)
        .first()
    )
    if wants_updates is False:
        return

    if kind == KIND_INCIDENT:
        number, title = ticket.ticket_number, ticket.title
    else:
        number, title = ticket.ticketNumber, ticket.title or ticket.category

    create_status_notification(
        user=owner,
        ticket_number=number,
        title=title,
        status_label=STATUS_LABELS[new_status],
        resolution_summary=summary if new_status == RESOLVED else "",
    )

class TicketStatusUpdateView(APIView):
    permission_classes = [CanUpdateTicketStatus]

    @extend_schema(
        tags=["Tickets"],
        summary="Update a ticket's status (Campus Action Officer)",
        request=TicketStatusUpdateSerializer,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(
                description="Invalid status, or resolution summary missing."
            ),
            403: OpenApiResponse(description="Not a Campus Action Officer."),
            404: OpenApiResponse(
                description=(
                    "No such ticket in the officer's campus and department."
                )
            ),
            409: OpenApiResponse(
                description=(
                    "The ticket is closed, awaiting approval, or already "
                    "in the requested status."
                )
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

        serializer = TicketStatusUpdateSerializer(
            data=request.data,
            context={
                "old_status": ticket.status,
                "hold_reason_required": (
                    ticket.status not in LOCKED_STATUSES
                ),
            },
        )
        serializer.is_valid(raise_exception=True)
        new_status = serializer.validated_data["status"]
        summary = serializer.validated_data["resolution_summary"]
        hold_reason = serializer.validated_data.get("hold_reason", "")

        old_status = ticket.status
        if old_status in LOCKED_STATUSES:
            return Response(
                {"detail": LOCKED_STATUSES[old_status]},
                status=status.HTTP_409_CONFLICT,
            )
        if new_status == old_status:
            return Response(
                {
                    "detail": (
                        f"The ticket is already {STATUS_LABELS[new_status]}."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        transitioned_at = timezone.now()
        updates = {
            "status": new_status,
            UPDATED_FIELD[kind]: transitioned_at,
        }
        if new_status == RESOLVED:
            updates.update(
                resolution_summary=summary,
                resolved_at=transitioned_at,
            )
        elif old_status == RESOLVED:
            updates["resolved_at"] = None

        # An officer who moves a ticket that auto-assignment only tagged takes
        # it over, so the requester sees the person really working on it. If
        # the tagged resolver does it, the tag is simply accepted.
        takes_over = ticket.auto_assigned and ticket.accepted_at is None
        previous_assignee = ticket.assigned_to if takes_over else None
        guard = {}
        if takes_over:
            updates.update(
                assigned_to=request.user,
                accepted_at=transitioned_at,
                auto_assigned=False,
            )
            guard = {"auto_assigned": True, "accepted_at__isnull": True}

        # The status change and its notification succeed or fail together.
        with transaction.atomic():
            if kind == KIND_INCIDENT and old_status == RESOLVED:
                target = SLATarget.objects.filter(
                    category_id=ticket.category_id,
                    priority=ticket.priority,
                    is_active=True,
                ).first()
                sla_due_at = (
                    transitioned_at + timedelta(minutes=target.target_minutes)
                    if target is not None
                    else None
                )
                reopened = Incident.objects.filter(
                    pk=ticket.pk,
                    status=old_status,
                    category_id=ticket.category_id,
                    priority=ticket.priority,
                    deleted_at__isnull=True,
                    **guard,
                ).update(
                    **updates,
                    sla_due_at=sla_due_at,
                    sla_escalation_episode=F("sla_escalation_episode") + 1,
                )
                if not reopened:
                    return Response(
                        {
                            "detail": (
                                "The ticket changed while the status update "
                                "was in progress."
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                ticket.refresh_from_db()
            else:

                updated = type(ticket).objects.filter(
                    pk=ticket.pk,
                    status=old_status,
                    deleted_at__isnull=True,
                    **guard,
                ).update(**updates)

            if takes_over:
                record_audit(
                    kind,
                    ticket,
                    request.user,
                    TicketAuditEntry.ACTION_SELF_ASSIGNED,
                    field="assigned_to",
                    old_value=(
                        previous_assignee.get_username()
                        if previous_assignee
                        else ""
                    ),
                    new_value=request.user.get_username(),
                )
                if (
                    previous_assignee is not None
                    and previous_assignee.pk != request.user.pk
                ):
                    number = (
                        ticket.ticket_number
                        if kind == KIND_INCIDENT
                        else ticket.ticketNumber
                    )
                    officer_name = (
                        getattr(
                            getattr(request.user, "profile", None),
                            "full_name",
                            "",
                        )
                        or request.user.get_username()
                    )
                    Notification.objects.create(
                        user=previous_assignee,
                        kind="ticket",
                        title=f"Ticket {number} was picked up",
                        message=(
                            "This ticket was tagged to you automatically. "
                            f"{officer_name} has picked it up."
                        ),
                        ticket_number=number,
                    )
                if not updated:
                    return Response(
                        {
                            "detail": (
                                "The ticket changed while the status update "
                                "was in progress."
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                ticket.refresh_from_db()
            record_status_change(
                kind,
                ticket,
                request.user,
                old_status,
                new_status,
                transitioned_at,
                requester_visible_reason=(
                    hold_reason if new_status == "PENDING_PARTS" else ""
                ),
            )
            notify_requester(kind, ticket, new_status, summary)

        return Response(
            {
                "ticket_number": (
                    ticket.ticket_number
                    if kind == KIND_INCIDENT
                    else ticket.ticketNumber
                ),
                "kind": kind,
                "status": ticket.status,
                "status_label": STATUS_LABELS[new_status],
                "resolution_summary": ticket.resolution_summary,
                "resolved_at": ticket.resolved_at,
                "last_updated": getattr(ticket, UPDATED_FIELD[kind]),
            }
        )