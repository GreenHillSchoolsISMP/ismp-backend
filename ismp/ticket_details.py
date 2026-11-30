"""The full details of one ticket, for the people who work on it.

GET technician/tickets/<ticket_number>/ gives what the queue list leaves out:
the description, who raised it and how to reach them, when each step happened,
the resolution, and the history of everything done to the ticket.

It sits on the campus queue's scope (``get_queue_scope``), so a person can only
open tickets they could already see in their queue. Like the work notes, it is
for the team: nothing here is ever shown to a requester.
"""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import get_queue_scope
from ismp.models import TicketAuditEntry
from ismp.oidc_auth import ISMPBearerRequired
from ismp.priority_labels import PRIORITY_LABELS
from ismp.ticket_state import closure_flags
from ismp.ticket_status import KIND_INCIDENT, find_ticket

HISTORY_LIMIT = 60

ACTION_WORDS = {
    TicketAuditEntry.ACTION_TICKET_CREATED: "Ticket raised",
    TicketAuditEntry.ACTION_SELF_ASSIGNED: "Picked up",
    TicketAuditEntry.ACTION_ACCEPTED: "Accepted",
    TicketAuditEntry.ACTION_REASSIGNED: "Reassigned",
    TicketAuditEntry.ACTION_AUTO_ASSIGNED: "Assigned automatically",
    TicketAuditEntry.ACTION_PRIORITY_CHANGED: "Priority changed",
    TicketAuditEntry.ACTION_STATUS_CHANGED: "Status changed",
    TicketAuditEntry.ACTION_TRANSFERRED: "Transferred",
    TicketAuditEntry.ACTION_SLA_ESCALATED: "Escalated",
    TicketAuditEntry.ACTION_AUTO_CLOSED: "Closed automatically",
    TicketAuditEntry.ACTION_RETURNED_TO_QUEUE: "Returned to the queue",
    TicketAuditEntry.ACTION_REQUISITION_RAISED: "Requisition raised",
    TicketAuditEntry.ACTION_REQUISITION_APPROVED: "Requisition approved",
    TicketAuditEntry.ACTION_REQUISITION_REJECTED: "Requisition rejected",
    TicketAuditEntry.ACTION_FIELD_EDITED: "Details edited",
    TicketAuditEntry.ACTION_REQUEST_APPROVED: "Request approved",
    TicketAuditEntry.ACTION_REQUEST_DECLINED: "Request declined",
    TicketAuditEntry.ACTION_REQUEST_PROVIDED: "Request provided",
    TicketAuditEntry.ACTION_PUBLIC_MESSAGE_SENT: "Message sent to the requester",
    "REQUESTER_REOPENED": "Reopened by the requester",
    "REQUESTER_CONFIRMED": "Confirmed by the requester",
}

STATUS_WORDS = {
    "OPEN": "Open",
    "SUBMITTED": "Submitted",
    "PENDING_APPROVAL": "Pending approval",
    "IN_PROGRESS": "In progress",
    "PENDING": "On hold",
    "PENDING_PARTS": "On hold",
    "RESOLVED": "Resolved",
    "REOPENED": "Reopened",
    "CLOSED": "Closed",
}

# Entries that only mark the start of recording, not something someone did.
HIDDEN_ACTIONS = {TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED}


class CanViewTicketDetails(BasePermission):
    message = "You do not have access to a campus department queue."

    def has_permission(self, request, view):
        return get_queue_scope(request.user) is not None


def _name(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    full = (profile.full_name if profile is not None else "") or ""
    return full.strip() or user.get_username()


def _change(entry):
    """A short sentence about what changed, for the timeline."""
    old, new = entry.old_value, entry.new_value
    if entry.field == "priority":
        old = PRIORITY_LABELS.get(old, old)
        new = PRIORITY_LABELS.get(new, new)
    elif entry.field == "status":
        old = STATUS_WORDS.get(old, old)
        new = STATUS_WORDS.get(new, new)
    if old and new:
        return f"{old} → {new}"
    return new or old or ""


def history_for(ticket):
    entries = (
        ticket.audit_entries.exclude(action__in=HIDDEN_ACTIONS)
        .order_by("-created_at", "-id")[:HISTORY_LIMIT]
    )
    return [
        {
            "action": entry.action,
            "label": ACTION_WORDS.get(entry.action, entry.action.replace("_", " ").capitalize()),
            "by": entry.actor_name or "System",
            "role": entry.actor_role,
            "change": _change(entry),
            "reason": entry.reason,
            "at": entry.created_at,
        }
        for entry in entries
    ]


def incident_details(ticket):
    requester = ticket.requester
    return {
        "description": ticket.description,
        "location": ticket.location,
        "raised_by": (
            _name(requester)
            if requester is not None
            else ticket.reporter_name or "A public reporter"
        ),
        "raised_by_email": (
            (requester.email if requester is not None else ticket.reporter_email) or ""
        ),
        "raised_by_phone": ticket.reporter_phone or "",
        "source": "Public form" if ticket.source == "public" else "Signed in",
        "category": ticket.category.name if ticket.category_id else "",
        "subcategory": ticket.subcategory.name if ticket.subcategory_id else "",
        "created_at": ticket.created_at,
        "accepted_at": ticket.accepted_at,
        "resolved_at": ticket.resolved_at,
        "closed_at": ticket.closed_at,
        "sla_due_at": ticket.sla_due_at,
        "resolution_summary": ticket.resolution_summary,
    }


def service_details(ticket):
    requester = ticket.requester
    return {
        "description": ticket.description,
        "location": ticket.service_location,
        "raised_by": _name(requester) if requester is not None else ticket.reportedBy,
        "raised_by_email": (requester.email if requester is not None else "") or "",
        "raised_by_phone": "",
        "source": "Signed in",
        "category": ticket.category,
        "subcategory": ticket.service.name if ticket.service_id else "",
        "created_at": ticket.createdAt,
        "accepted_at": ticket.accepted_at,
        "resolved_at": ticket.resolved_at,
        "closed_at": ticket.closed_at,
        "sla_due_at": getattr(ticket, "sla_due_at", None),
        "resolution_summary": ticket.resolution_summary,
    }


class TicketDetailsView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewTicketDetails]

    @extend_schema(
        tags=["Tickets"],
        summary="The full details and history of one ticket (queue roles)",
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="Not a member of a campus department queue."),
            404: OpenApiResponse(
                description="No such ticket in the user's campus and department."
            ),
        },
    )
    def get(self, request, ticket_number):
        _, scope = get_queue_scope(request.user)
        found = find_ticket(ticket_number.strip(), scope)
        if found is None:
            return Response({"detail": "Ticket not found."}, status=404)
        kind, ticket = found
        details = incident_details(ticket) if kind == KIND_INCIDENT else service_details(ticket)
        return Response(
            {
                "ticket_number": (
                    ticket.ticket_number if kind == KIND_INCIDENT else ticket.ticketNumber
                ),
                "kind": kind,
                "title": ticket.title,
                "status": ticket.status,
                **closure_flags(ticket),
                **details,
                "history": history_for(ticket),
            }
        )
