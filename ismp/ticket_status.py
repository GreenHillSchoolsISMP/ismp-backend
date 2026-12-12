"""Ticket status updates for Action Officers (CA-03).

PATCH technician/tickets/<ticket_number>/status/ moves an incident or service
request to In Progress, Pending Parts or Resolved. Like the queue (CA-01), it
uses ``request.user`` and the role, campus and department on the officer's
UserProfile: an officer can only update tickets they could see in their queue.

A ticket that has not started must be picked up or accepted by an officer
before its status can be changed.
"""



from django.db import transaction
from django.db.models import F
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.accounts import create_status_notification
from ismp.audit import (
    MAX_HOLD_REASON_LENGTH,
    record_status_change,
    validate_status_transition_reason,
)
from ismp.campus_queue import (
    ROLE_DEPARTMENT_HEAD,
    ROLE_ADMINISTRATOR,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import (
    Incident,
    Notification,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.oidc_auth import ISMPBearerRequired
from ismp.sla_clock import transition_clock
from ismp.sla_service import transition_service_clock
from ismp.ticket_closure_info import closure_deadline

# Widen this set if supervisors or administrators should update tickets too.
# Who can move a ticket through In Progress, Pending Parts and Resolved.
STATUS_UPDATE_ROLES = {
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_ADMINISTRATOR,
}

RESOLVED = "RESOLVED"
STATUS_LABELS = {
    "IN_PROGRESS": "In Progress",
    "PENDING_PARTS": "Pending Parts",
    "REOPENED": "Reopened",
    RESOLVED: "Resolved",
}

# Current statuses an officer cannot move a ticket out of.
LOCKED_STATUSES = {
    "CLOSED": "A closed ticket can no longer be updated.",
    "PENDING_APPROVAL": "This request is still waiting for approval.",
}

# Tickets in these statuses have not been started. Nobody can change their
# status until an officer has picked them up or accepted them.
NOT_STARTED_STATUSES = {"OPEN", "SUBMITTED", "REOPENED"}
PICK_FIRST_MESSAGE = (
    "Pick up or accept this ticket before updating its status."
)

KIND_INCIDENT = "incident"
KIND_SERVICE = "service"
UPDATED_FIELD = {KIND_INCIDENT: "updated_at", KIND_SERVICE: "updatedAt"}
MAX_SUMMARY_LENGTH = 2000


class CanUpdateTicketStatus(BasePermission):
    message = (
        "Only an Action Officer, Department Supervisor, Department Head "
        "or Administrator can update ticket status."
    )

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) in STATUS_UPDATE_ROLES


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
                        (
                        "A hold reason can only be provided when putting "
                        "the ticket on hold."
            )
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


def notify_requester(kind, ticket, new_status, summary, transition_at=None):
    """Send the requester an in-app notification about the new status."""

    # A report made without signing in has no account to notify.
    owner = ticket.requester
    if owner is None:
        return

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

    if transition_at is None:
        transition = (
            ticket.audit_entries.filter(
                action=TicketAuditEntry.ACTION_STATUS_CHANGED,
                new_value=new_status,
            )
            .order_by("-created_at", "-pk")
            .first()
        )
        transition_at = transition.created_at if transition else timezone.now()

    status_label = STATUS_LABELS.get(
        new_status,
        ticket.get_status_display(),
    )
    notification_title = f"Ticket {number} is now {status_label}"
    notification_message = f'"{title}" is now {status_label}.'
    if new_status == RESOLVED and summary:
        notification_message += f" Resolution: {summary}"
    if Notification.objects.filter(
        user=owner,
        kind="ticket",
        ticket_number=number or "",
        title=notification_title,
        message=notification_message,
        created_at=transition_at,
    ).exists():
        return

    create_status_notification(
        user=owner,
        ticket_number=number,
        title=title,
        status_label=status_label,
        resolution_summary=summary if new_status == RESOLVED else "",
        transition_at=transition_at,
    )

def apply_status_transition(
    user,
    kind,
    ticket,
    old_status,
    new_status,
    summary="",
    hold_reason="",
    certificate_trigger=None,
):
    """Move a ticket to ``new_status``: the change, its clock, history and notices.

    Returns ``None`` when it worked, or a 409 ``Response`` when the ticket
    changed underneath. The caller has already checked who may do this and
    that the move is allowed. On success ``ticket`` is refreshed.

    ``certificate_trigger`` is passed by the two actions that mean ISMP
    finished the work (the normal Resolve action and the provide step). It is
    left empty by every other move, so forwarding to Procurement -- which also
    resolves the request -- never makes a completion certificate.
    """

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
    if kind == KIND_INCIDENT and (
        new_status == RESOLVED or old_status == RESOLVED
    ):
        updates["unpicked_since"] = (
            transitioned_at
            if old_status == RESOLVED
            and (
                ticket.assigned_to_id is None
                or ticket.accepted_at is None
            )
            else None
        )
        updates["unpicked_episode"] = F("unpicked_episode") + 1

    if kind == KIND_INCIDENT:
        clock_updates = transition_clock(
            ticket, old_status, new_status, transitioned_at
        )
    else:
        clock_updates = transition_service_clock(
            ticket, old_status, new_status, transitioned_at
        )

    # The status change and its notification succeed or fail together.
    with transaction.atomic():
        if kind == KIND_INCIDENT and old_status == RESOLVED:
            
            reopened = Incident.objects.filter(
                pk=ticket.pk,
                status=old_status,
                category_id=ticket.category_id,
                priority=ticket.priority,
                deleted_at__isnull=True,
            ).update(
                **updates,
                **clock_updates,
                sla_breach_at=None,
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
            ).update(**updates, **clock_updates)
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
            user,
            old_status,
            new_status,
            transitioned_at,
            requester_visible_reason=(
                hold_reason if new_status == "PENDING_PARTS" else ""
            ),
        )
        notify_requester(
            kind,
            ticket,
            new_status,
            summary,
            transition_at=transitioned_at,
        )
        # A request closed some other way than the return step still frees the
        # units it was holding. Nobody checked their condition, so none is set.
        if kind == KIND_SERVICE and new_status == RESOLVED:
            from ismp.resource_allocation import give_back

            give_back(
                ticket, user, transitioned_at, "", "Resolved without a return check."
            )
            # Resolved is when the completion certificate is made. Doing it
            # again (a second Resolved) finds the existing one and changes
            # nothing.
            from ismp.certificates import ensure_certificate

            ensure_certificate(
                ticket,
                user,
                created_at=transitioned_at,
                trigger=certificate_trigger,
            )
    return None


OWN_TICKET_MESSAGE = (
    "You raised this ticket, so you cannot work it yourself. "
    "Another officer, supervisor or head needs to take it up."
)


class TicketStatusUpdateView(APIView):
    permission_classes = [ISMPBearerRequired, CanUpdateTicketStatus]

    @extend_schema(
        tags=["Tickets"],
        summary="Update a ticket's status (Action Officer)",
        request=TicketStatusUpdateSerializer,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(
                description="Invalid status, or resolution summary missing."
            ),
            403: OpenApiResponse(description="Not an Action Officer."),
            404: OpenApiResponse(
                description=(
                    "No such ticket in the officer's campus and department."
                )
            ),
            409: OpenApiResponse(
                description=(
                    "The ticket is closed, awaiting approval, not yet picked "
                    "up or accepted, or already in the requested status."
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

        if ticket.requester_id is not None and ticket.requester_id == request.user.pk:
            return Response(
                {"detail": OWN_TICKET_MESSAGE},
                status=status.HTTP_409_CONFLICT,
            )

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
        if old_status in NOT_STARTED_STATUSES and (
            ticket.assigned_to_id is None or ticket.accepted_at is None
        ):
            return Response(
                {"detail": PICK_FIRST_MESSAGE},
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

        if kind == KIND_SERVICE and new_status == RESOLVED:
            from ismp.certificates import TRIGGER_RESOLVED

            certificate_trigger = TRIGGER_RESOLVED
        else:
            certificate_trigger = None
        conflict = apply_status_transition(
            request.user,
            kind,
            ticket,
            old_status,
            new_status,
            summary,
            hold_reason,
            certificate_trigger=certificate_trigger,
        )
        if conflict is not None:
            return conflict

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
                "closure_deadline_at": closure_deadline(ticket),
                "last_updated": getattr(ticket, UPDATED_FIELD[kind]),
            }
        )