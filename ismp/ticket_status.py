"""Ticket status updates for Campus Action Officers (CA-03).

PATCH technician/tickets/<ticket_number>/status/ moves an incident or service
request to In Progress, Pending Parts or Resolved. Like the queue (CA-01), it
uses ``request.user`` and the role, campus and department on the officer's
UserProfile: an officer can only update tickets they could see in their queue.
"""

from rest_framework import serializers
from rest_framework.permissions import BasePermission

from ismp.accounts import create_status_notification, get_default_user
from ismp.campus_queue import ROLE_OFFICER, get_queue_scope
from ismp.models import Incident, ServiceRequest, UserProfile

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

    def validate(self, attrs):
        summary = attrs.get("resolution_summary", "")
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