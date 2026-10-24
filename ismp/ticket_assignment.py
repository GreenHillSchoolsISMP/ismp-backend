"""Self-assign and accept tickets (CA-02).

POST technician/tickets/<ticket_number>/assign-to-me/ claims an unassigned
ticket. POST technician/tickets/<ticket_number>/accept/ accepts a ticket that
is assigned to the signed-in officer.

Like the queue (CA-01) and status updates (CA-03), this uses ``request.user``
and the role, campus and department on the officer's UserProfile, so an
officer can only reach tickets they could see in their queue.

Claims are made with a single conditional UPDATE, so when two officers go for
the same ticket at the same moment the database lets exactly one of them win.
"""

from django.db import transaction
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.audit import record_audit
from ismp.campus_queue import ROLE_OFFICER, get_queue_scope
from ismp.models import Incident, ServiceRequest, TicketAuditEntry
from ismp.ticket_status import (
    KIND_INCIDENT,
    UPDATED_FIELD,
    find_ticket,
    notify_requester,
)

# Widen this set if supervisors or administrators should claim tickets too.
ASSIGN_ROLES = {ROLE_OFFICER}

# Statuses that nobody can claim or accept a ticket in.
UNASSIGNABLE_STATUSES = {
    "CLOSED": "A closed ticket can no longer be assigned.",
    "RESOLVED": "A resolved ticket can no longer be assigned.",
    "PENDING_APPROVAL": "This request is still waiting for approval.",
}

# Tickets in these statuses have not been started. Claiming or accepting one
# moves it to In Progress. Waiting statuses (Pending, Pending Parts) and
# tickets already In Progress keep the status they have.
NOT_STARTED_STATUSES = {"OPEN", "SUBMITTED"}
STARTED_STATUS = "IN_PROGRESS"

class CanAssignTickets(BasePermission):
    message = "Only a Campus Action Officer can assign or accept tickets."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and scope[0].role in ASSIGN_ROLES


def _display_name(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    full_name = profile.full_name if profile is not None else ""
    return full_name or user.get_username()


def _ticket_number(kind, ticket):
    return (
        ticket.ticket_number if kind == KIND_INCIDENT else ticket.ticketNumber
    )


def _model_for(kind):
    return Incident if kind == KIND_INCIDENT else ServiceRequest


def _payload(kind, ticket):
    return {
        "ticket_number": _ticket_number(kind, ticket),
        "kind": kind,
        "status": ticket.status,
        "assigned_to_id": ticket.assigned_to_id,
        "assigned_to_name": _display_name(ticket.assigned_to),
        "accepted_at": ticket.accepted_at,
        "last_updated": getattr(ticket, UPDATED_FIELD[kind]),
    }


def _conflict(detail):
    return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)

def _start_work(kind, ticket, actor, now):
    """Move a ticket that has not started to In Progress.

    Runs inside the claim's transaction. The update only matches while the
    ticket still has the status we read, so a concurrent change is never
    overwritten. Returns True if the status changed.
    """

    old_status = ticket.status
    if old_status not in NOT_STARTED_STATUSES:
        return False

    moved = (
        _model_for(kind)
        .objects.filter(pk=ticket.pk, status=old_status)
        .update(status=STARTED_STATUS, **{UPDATED_FIELD[kind]: now})
    )
    if not moved:
        return False

    ticket.refresh_from_db()
    record_audit(
        kind,
        ticket,
        actor,
        TicketAuditEntry.ACTION_STATUS_CHANGED,
        field="status",
        old_value=old_status,
        new_value=STARTED_STATUS,
    )
    notify_requester(kind, ticket, STARTED_STATUS, "")
    return True

class TicketAssignmentBaseView(APIView):
    permission_classes = [CanAssignTickets]

    def _find(self, request, ticket_number):
        _, scope = get_queue_scope(request.user)
        return find_ticket(ticket_number.strip(), scope)

    @staticmethod
    def _not_found():
        return Response(
            {"detail": "Ticket not found."},
            status=status.HTTP_404_NOT_FOUND,
        )


class SelfAssignTicketView(TicketAssignmentBaseView):
    @extend_schema(
        tags=["Tickets"],
        summary="Assign an unassigned ticket to me (Campus Action Officer)",
        request=None,
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="Not a Campus Action Officer."),
            404: OpenApiResponse(
                description=(
                    "No such ticket in the officer's campus and department."
                )
            ),
            409: OpenApiResponse(
                description=(
                    "The ticket is already assigned, or is closed, resolved "
                    "or awaiting approval."
                )
            ),
        },
    )
    def post(self, request, ticket_number):
        found = self._find(request, ticket_number)
        if found is None:
            return self._not_found()
        kind, ticket = found

        now = timezone.now()
        with transaction.atomic():
            # Succeeds only while the ticket is still unassigned, so two
            # officers can never both claim it.
            claimed = (
                _model_for(kind)
                .objects.filter(pk=ticket.pk, assigned_to__isnull=True)
                .exclude(status__in=UNASSIGNABLE_STATUSES)
                .update(
                    assigned_to=request.user,
                    accepted_at=now,
                    **{UPDATED_FIELD[kind]: now},
                )
            )
            if claimed:
                ticket.refresh_from_db()
                record_audit(
                    kind,
                    ticket,
                    request.user,
                    TicketAuditEntry.ACTION_SELF_ASSIGNED,
                    field="assigned_to",
                    new_value=request.user.get_username(),
                )
                _start_work(kind, ticket, request.user, now)

        if not claimed:
            ticket.refresh_from_db()
            if ticket.status in UNASSIGNABLE_STATUSES:
                return _conflict(UNASSIGNABLE_STATUSES[ticket.status])
            if ticket.assigned_to_id == request.user.pk:
                return _conflict("This ticket is already assigned to you.")
            return _conflict("This ticket is already assigned to someone else.")

        return Response(_payload(kind, ticket))


class AcceptTicketView(TicketAssignmentBaseView):
    @extend_schema(
        tags=["Tickets"],
        summary="Accept a ticket assigned to me (Campus Action Officer)",
        request=None,
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="Not a Campus Action Officer."),
            404: OpenApiResponse(
                description=(
                    "No such ticket in the officer's campus and department."
                )
            ),
            409: OpenApiResponse(
                description=(
                    "The ticket is not assigned to this officer, is already "
                    "accepted, or is closed, resolved or awaiting approval."
                )
            ),
        },
    )
    def post(self, request, ticket_number):
        found = self._find(request, ticket_number)
        if found is None:
            return self._not_found()
        kind, ticket = found

        now = timezone.now()
        with transaction.atomic():
            accepted = (
                _model_for(kind)
                .objects.filter(
                    pk=ticket.pk,
                    assigned_to=request.user,
                    accepted_at__isnull=True,
                )
                .exclude(status__in=UNASSIGNABLE_STATUSES)
                .update(accepted_at=now, **{UPDATED_FIELD[kind]: now})
            )
            if accepted:
                ticket.refresh_from_db()
                record_audit(
                    kind,
                    ticket,
                    request.user,
                    TicketAuditEntry.ACTION_ACCEPTED,
                    field="accepted_at",
                    new_value=now.isoformat(),
                )
                _start_work(kind, ticket, request.user, now)

        if not accepted:
            ticket.refresh_from_db()
            if ticket.status in UNASSIGNABLE_STATUSES:
                return _conflict(UNASSIGNABLE_STATUSES[ticket.status])
            if ticket.assigned_to_id != request.user.pk:
                return _conflict("This ticket is not assigned to you.")
            return _conflict("You have already accepted this ticket.")

        return Response(_payload(kind, ticket))