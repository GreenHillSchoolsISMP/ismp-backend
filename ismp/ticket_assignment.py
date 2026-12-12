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
from django.db.models import Count, F, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.audit import record_audit, record_status_change
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import (
    Incident,
    IncidentSlaEscalation,
    Notification,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.oidc_auth import ISMPBearerRequired
from ismp.suggestions import close_suggestions, close_suggestions_on_reassign
from ismp.ticket_status import (
    KIND_INCIDENT,
    KIND_SERVICE,
    NOT_STARTED_STATUSES,
    UPDATED_FIELD,
    find_ticket,
    OWN_TICKET_MESSAGE,
    notify_requester,
)

# Who can claim an unassigned ticket or accept one that was assigned to them.
ASSIGN_ROLES = {
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_ADMINISTRATOR,
}

# Statuses that nobody can claim or accept a ticket in.
UNASSIGNABLE_STATUSES = {
    "CLOSED": "A closed ticket can no longer be assigned.",
    "RESOLVED": "A resolved ticket can no longer be assigned.",
    "PENDING_APPROVAL": "This request is still waiting for approval.",
}


# A reopened ticket is assigned by a supervisor, never claimed by an officer.
REOPENED_STATUS = "REOPENED"
REOPENED_SELF_ASSIGN_MESSAGE = (
    "This ticket was reopened. A supervisor will assign it."
)
REOPENED_SAME_PERSON_MESSAGE = (
    "You resolved this ticket last, so it needs someone else. "
    "Assign it to another officer or escalate it."
)

# Tickets in these statuses have not been started. Claiming or accepting one
# moves it to In Progress. Waiting statuses (Pending, Pending Parts) and
# tickets already In Progress keep the status they have.
STARTED_STATUS = "IN_PROGRESS"
INCIDENT_REASSIGNABLE_STATUSES = {
    "OPEN",
    "REOPENED",
    "IN_PROGRESS",
    "PENDING",
    "PENDING_PARTS",
}
SERVICE_REASSIGNABLE_STATUSES = {
    "SUBMITTED",
    "OPEN",
    "REOPENED",
    "IN_PROGRESS",
    "PENDING_PARTS",
}
REASSIGNABLE_STATUSES = {
    KIND_INCIDENT: INCIDENT_REASSIGNABLE_STATUSES
    & {value for value, _ in Incident.STATUS_CHOICES},
    KIND_SERVICE: SERVICE_REASSIGNABLE_STATUSES
    & {value for value, _ in ServiceRequest.STATUS_CHOICES},
}
ACTIVE_WORKLOAD_STATUSES = {
    KIND_INCIDENT: REASSIGNABLE_STATUSES[KIND_INCIDENT],
    KIND_SERVICE: REASSIGNABLE_STATUSES[KIND_SERVICE],
}
MAX_REASSIGNMENT_REASON_LENGTH = 2000

class CanAssignTickets(BasePermission):
    message = (
        "Only an Action Officer, Department Supervisor, Department Head "
        "or Administrator can assign or accept tickets."
    )

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) in ASSIGN_ROLES


REASSIGN_ROLES = {ROLE_SUPERVISOR, ROLE_DEPARTMENT_HEAD, ROLE_ADMINISTRATOR}

def last_resolver(kind, ticket):
    """The person who last marked this ticket Resolved, or None if unknown."""
    owner = (
        {"incident": ticket}
        if kind == KIND_INCIDENT
        else {"service_request": ticket}
    )
    entry = (
        TicketAuditEntry.objects.filter(
            **owner,
            action=TicketAuditEntry.ACTION_STATUS_CHANGED,
            new_value="RESOLVED",
            actor__isnull=False,
        )
        .select_related("actor")
        .order_by("-created_at", "-id")
        .first()
    )
    return entry.actor if entry else None


def last_resolver_name(kind, ticket):
    person = last_resolver(kind, ticket)
    return _display_name(person) if person is not None else ""

class CanReassignTickets(BasePermission):
    message = (
        "Only a Department Supervisor, Department Head or Administrator "
        "can assign tickets."
    )

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) in REASSIGN_ROLES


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

def _ticket_title(kind, ticket):
    if kind == KIND_INCIDENT:
        return ticket.title
    return ticket.title or ticket.category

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
    record_status_change(kind, ticket, actor, old_status, STARTED_STATUS, now)
    notify_requester(
        kind,
        ticket,
        STARTED_STATUS,
        "",
        transition_at=now,
    )
    return True

class TicketAssignmentBaseView(APIView):
    permission_classes = [ISMPBearerRequired, CanAssignTickets]

    def _find(self, request, ticket_number):
        _, scope = get_queue_scope(request.user)
        return find_ticket(ticket_number.strip(), scope)

    @staticmethod
    def _not_found():
        return Response(
            {"detail": "Ticket not found."},
            status=status.HTTP_404_NOT_FOUND,
        )


class ReassignTicketSerializer(serializers.Serializer):
    technician_id = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(
        allow_blank=False,
        trim_whitespace=True,
        max_length=MAX_REASSIGNMENT_REASON_LENGTH,
    )

    def validate_reason(self, value):
        if not value:
            raise serializers.ValidationError(
                "Enter a reason for reassigning this ticket."
            )
        return value


def is_escalated(kind, ticket):
    """True while an incident has an open SLA escalation in its current episode.

    Only incidents are escalated, so a service request never is.
    """
    if kind != KIND_INCIDENT:
        return False
    return IncidentSlaEscalation.objects.filter(
        incident_id=ticket.pk, episode=ticket.sla_escalation_episode
    ).exists()


class ReassignTicketBaseView(TicketAssignmentBaseView):
    permission_classes = [ISMPBearerRequired, CanReassignTickets]

    def _find(self, request, ticket_number):
        _, scope = get_queue_scope(request.user)
        return find_ticket(ticket_number.strip(), scope)

    @staticmethod
    def _eligible_profiles(ticket, actor_role=None, kind=None):
        """The officers this ticket can be given to.

        Normally those of the ticket's own campus and department. An
        Administrator moving an escalated ticket may pick any officer. A
        reopened ticket never goes back to the officer who resolved it last.
        """
        officers = UserProfile.objects.filter(
            role=ROLE_OFFICER, user__is_active=True
        ).select_related("user", "campus", "department")
        if not (
            actor_role == ROLE_ADMINISTRATOR
            and kind is not None
            and is_escalated(kind, ticket)
        ):
            officers = officers.filter(
                campus_id=ticket.campus_id,
                department_id=ticket.department_id,
            )
        if kind is not None and ticket.status == REOPENED_STATUS:
            resolver = last_resolver(kind, ticket)
            if resolver is not None:
                officers = officers.exclude(user_id=resolver.pk)
        return officers
    
class EligibleTechniciansView(ReassignTicketBaseView):
    @extend_schema(
        tags=["Tickets"],
        summary="List eligible technicians and active workload",
        request=None,
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(
                description="Not a Department Supervisor."
            ),
            404: OpenApiResponse(
                description="Ticket not found in the supervisor's scope."
            ),
        },
    )
    def get(self, request, ticket_number):
        found = self._find(request, ticket_number)
        if found is None:
            return self._not_found()
        kind, ticket = found
        profiles = self._eligible_profiles(
            ticket, role_for(request.user), kind
        )
        technician_ids = list(
            profiles.values_list("user_id", flat=True)
        )

        incident_counts = dict(
            Incident.objects.filter(
                assigned_to_id__in=technician_ids,
                status__in=ACTIVE_WORKLOAD_STATUSES[KIND_INCIDENT],
                deleted_at__isnull=True,
            )
            .values("assigned_to_id")
            .annotate(total=Count("pk"))
            .values_list("assigned_to_id", "total")
        )
        # Legacy INCIDENT rows in ServiceRequest duplicate tickets represented
        # by Incident and are deliberately excluded, like the campus queue.
        service_counts = dict(
            ServiceRequest.objects.filter(
                assigned_to_id__in=technician_ids,
                ticket_type="SERVICE",
                status__in=ACTIVE_WORKLOAD_STATUSES[KIND_SERVICE],
                deleted_at__isnull=True,
            )
            .values("assigned_to_id")
            .annotate(total=Count("pk"))
            .values_list("assigned_to_id", "total")
        )

        return Response(
            {
                "ticket_number": _ticket_number(kind, ticket),
                "reopened": ticket.status == REOPENED_STATUS,
                "last_handled_by": (
                    last_resolver_name(kind, ticket)
                    if ticket.status == REOPENED_STATUS
                    else ""
                ),
                "technicians": [
                    {
                        "technician_id": profile.user_id,
                        "name": (
                            profile.full_name
                            or profile.user.get_username()
                        ),
                        "active_ticket_count": (
                            incident_counts.get(profile.user_id, 0)
                            + service_counts.get(profile.user_id, 0)
                        ),
                        "campus": profile.campus.name if profile.campus else "",
                        "department": (
                            profile.department.name if profile.department else ""
                        ),
                    }
                    for profile in profiles
                ],
            }
        )


class ReassignTicketView(ReassignTicketBaseView):
    @extend_schema(
        tags=["Tickets"],
        summary="Reassign a ticket (Department Supervisor)",
        request=ReassignTicketSerializer,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(
                description="Invalid technician or reassignment reason."
            ),
            403: OpenApiResponse(
                description="Not a Department Supervisor."
            ),
            404: OpenApiResponse(
                description="Ticket not found in the supervisor's scope."
            ),
            409: OpenApiResponse(
                description="Ticket status, assignee, or state prevents reassignment."
            ),
        },
    )
    def post(self, request, ticket_number):
        found = self._find(request, ticket_number)
        if found is None:
            return self._not_found()
        kind, ticket = found

        role = role_for(request.user)
        if (
            role == ROLE_ADMINISTRATOR
            and ticket.assigned_to_id is not None
            and not is_escalated(kind, ticket)
        ):
            return Response(
                {
                    "detail": (
                        "Administrators can reassign a ticket that has an "
                        "assignee only when it is escalated. Ask a "
                        "supervisor to reassign this one."
                    )
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = ReassignTicketSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        technician_id = serializer.validated_data["technician_id"]
        reason = serializer.validated_data["reason"]
        resolver = last_resolver(kind, ticket)
        if (
            ticket.status == REOPENED_STATUS
            and resolver is not None
            and resolver.pk == technician_id
        ):
            return Response(
                {
                    "technician_id": [
                        ("This officer resolved the ticket last. "
                        "Choose someone else.")
                    ]
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        new_assignee = self._eligible_profiles(ticket, role, kind).filter(
            user_id=technician_id
        ).first()
        if new_assignee is None:
            return Response(
                {
                    "technician_id": [
                        ("Select an active Action Officer in this "
                        "ticket's campus and department.")
                    ]
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        allowed_statuses = REASSIGNABLE_STATUSES[kind]
        if ticket.status not in allowed_statuses:
            return _conflict(
                "This ticket's status does not allow reassignment."
            )
        if ticket.assigned_to_id == new_assignee.user_id:
            return _conflict("This ticket is already assigned to that technician.")

        model = _model_for(kind)
        now = timezone.now()
        old_assignee_id = ticket.assigned_to_id
        old_assignee_name = (
            ticket.assigned_to.get_username()
            if ticket.assigned_to_id
            else ""
        )
        new_assignee_name = new_assignee.user.get_username()
        with transaction.atomic():
            updated = (
                model.objects.filter(
                    pk=ticket.pk,
                    status=ticket.status,
                    status__in=allowed_statuses,
                    assigned_to_id=old_assignee_id,
                    deleted_at__isnull=True,
                )
                .update(
                    assigned_to_id=new_assignee.user_id,
                    accepted_at=None,
                    auto_assigned=False,
                    **(
                        {
                            "unpicked_since": now,
                            "unpicked_episode": F("unpicked_episode") + 1,
                            "sla_escalation_episode": (
                                F("sla_escalation_episode") + 1
                            ),
                        }
                        if kind == KIND_INCIDENT
                        else {}
                    ),
                    **(
                        {"unpicked_since": now, "unpicked_episode": F("unpicked_episode") + 1}
                        if kind != KIND_INCIDENT
                        else {}
                    ),
                    **{UPDATED_FIELD[kind]: now},
                )
            )
            if not updated:
                return _conflict(
                    "The ticket changed while reassignment was in progress."
                )

            ticket.refresh_from_db()
            
            record_audit(
                kind,
                ticket,
                request.user,
                TicketAuditEntry.ACTION_REASSIGNED,
                field="assigned_to",
                old_value=old_assignee_name,
                new_value=new_assignee_name,
                reason=reason,
            )
            number = _ticket_number(kind, ticket)
            title = (
                ticket.title
                if kind == KIND_INCIDENT
                else ticket.title or ticket.category
            )
            close_suggestions_on_reassign(
                ticket, new_assignee.user, number, title
            )
            if old_assignee_id:
                Notification.objects.create(
                    user_id=old_assignee_id,
                    kind="ticket",
                    title=f"Ticket {number} was reassigned",
                    message=(
                        f'"{title}" was reassigned to {new_assignee_name}. '
                        f"Reason: {reason}"
                    ),
                    ticket_number=number,
                )
            Notification.objects.create(
                user_id=new_assignee.user_id,
                kind="ticket",
                title=f"Ticket {number} was assigned to you",
                message=(
                    f'"{title}" was reassigned to you by '
                    f"{_display_name(request.user)}. Reason: {reason}"
                ),
                ticket_number=number,
            )

        return Response(_payload(kind, ticket))


class SelfAssignTicketView(TicketAssignmentBaseView):
    @extend_schema(
        tags=["Tickets"],
        summary="Pick up an unassigned or automatically tagged ticket",
        request=None,
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="Not an Action Officer."),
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
        if ticket.requester_id is not None and ticket.requester_id == request.user.pk:
            return _conflict(OWN_TICKET_MESSAGE)
        role = role_for(request.user)
        resolver = last_resolver(kind, ticket)
        may_take_reopened = role == ROLE_SUPERVISOR and (
            resolver is None or resolver.pk != request.user.pk
        )
        reopened_blocked = set() if may_take_reopened else {REOPENED_STATUS}

        now = timezone.now()
        previous_assignee = ticket.assigned_to
        was_tagged = ticket.auto_assigned
        with transaction.atomic():
            # Succeeds while the ticket is unassigned, or while it is only
            # tagged by auto-assignment and nobody has accepted it yet.
            # Only one officer can win: the winning update clears
            # auto_assigned, so every later claim stops matching.
            claimed = (
                _model_for(kind)
                .objects.filter(
                    Q(assigned_to__isnull=True)
                    | Q(auto_assigned=True, accepted_at__isnull=True),
                    pk=ticket.pk,
                )
                .exclude(status__in=UNASSIGNABLE_STATUSES)
                .exclude(status__in=reopened_blocked)
                .update(
                    assigned_to=request.user,
                    accepted_at=now,
                    auto_assigned=False,
                    **(
                        {
                            "unpicked_since": None,
                            "unpicked_episode": F("unpicked_episode") + 1,
                        }
                    ),
                    **{UPDATED_FIELD[kind]: now},
                )
            )
            if claimed:
                ticket.refresh_from_db()
                close_suggestions(
                    ticket,
                    request.user,
                    _ticket_number(kind, ticket),
                    _ticket_title(kind, ticket),
                    was_tagged=was_tagged,
                    skip_user_ids=(
                        [previous_assignee.pk]
                        if previous_assignee is not None
                        else []
                    ),
                )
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
                    number = _ticket_number(kind, ticket)
                    Notification.objects.create(
                        user=previous_assignee,
                        kind="ticket",
                        title=f"Ticket {number} was picked up",
                        message=(
                            "This ticket was tagged to you automatically. "
                            f"{_display_name(request.user)} has picked it up."
                        ),
                        ticket_number=number,
                    )
                _start_work(kind, ticket, request.user, now)

        if not claimed:
            ticket.refresh_from_db()
            if ticket.status in UNASSIGNABLE_STATUSES:
                return _conflict(UNASSIGNABLE_STATUSES[ticket.status])
            if ticket.status == REOPENED_STATUS and not may_take_reopened:
                return _conflict(
                    REOPENED_SAME_PERSON_MESSAGE
                    if role == ROLE_SUPERVISOR
                    else REOPENED_SELF_ASSIGN_MESSAGE
                )
            if ticket.assigned_to_id == request.user.pk:
                return _conflict("This ticket is already assigned to you.")
            return _conflict("This ticket is already assigned to someone else.")

        return Response(_payload(kind, ticket))


class AcceptTicketView(TicketAssignmentBaseView):
    @extend_schema(
        tags=["Tickets"],
        summary="Accept a ticket assigned to me (Action Officer)",
        request=None,
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="Not an Action Officer."),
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
        if ticket.requester_id is not None and ticket.requester_id == request.user.pk:
            return _conflict(OWN_TICKET_MESSAGE)

        now = timezone.now()
        was_tagged = ticket.auto_assigned
        with transaction.atomic():
            accepted = (
                _model_for(kind)
                .objects.filter(
                    pk=ticket.pk,
                    assigned_to=request.user,
                    accepted_at__isnull=True,
                )
                .exclude(status__in=UNASSIGNABLE_STATUSES)
                .update(
                    accepted_at=now,
                    auto_assigned=False,
                    **(
                        {
                            "unpicked_since": None,
                            "unpicked_episode": F("unpicked_episode") + 1,
                        }
                    ),
                    **{UPDATED_FIELD[kind]: now},
                )
            )
            if accepted:
                ticket.refresh_from_db()
                close_suggestions(
                    ticket,
                    request.user,
                    _ticket_number(kind, ticket),
                    _ticket_title(kind, ticket),
                    was_tagged=was_tagged,
                )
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