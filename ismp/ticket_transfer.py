"""Transfer a ticket to another department or campus (DS-04).

POST technician/tickets/<ticket_number>/transfer/ moves an incident or service
request to a different department, a different campus, or both, with a
mandatory reason.

Like the queue (CA-01), the status update (CA-03) and reassignment (CA-02),
this uses ``request.user`` and the role, campus and department on the
officer's UserProfile: a Department Supervisor can only reach tickets in their
own campus and department, while an Administrator can reach any ticket.

Transfer is not reassignment. Reassignment moves a ticket between officers of
the same team and never touches routing; this moves the ticket between teams,
so the previous technician is released and the ticket returns to the
destination queue.

The change is applied with a single conditional UPDATE, so a ticket that moved
while the request was in flight is never overwritten. The ticket update, its
audit entries, the suggested-resolver cleanup and the team notifications all
run in one transaction and succeed or fail together.
"""

from django.contrib.auth import get_user_model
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
from ismp import access
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Notification,
    Service,
    ServiceRequest,
    Subcategory,
    TicketAuditEntry,
    UserProfile,
)
from ismp.oidc_auth import ISMPBearerRequired
from ismp.services import determine_priority_and_sla
from ismp.sla_clock import change_priority_clock
from ismp.suggestions import clear_suggested
from ismp.ticket_events import announce_transfer
from ismp.ticket_assignment import (
    MAX_REASSIGNMENT_REASON_LENGTH,
    REASSIGNABLE_STATUSES,
    UNASSIGNABLE_STATUSES,
)
from ismp.ticket_status import (
    KIND_INCIDENT,
    KIND_SERVICE,
    UPDATED_FIELD,
    find_ticket,
)

TRANSFER_ROLES = {ROLE_SUPERVISOR, ROLE_ADMINISTRATOR,ROLE_DEPARTMENT_HEAD}

# The teams a transfer is announced to, matching the reassignment notices.
TEAM_ROLES = (ROLE_OFFICER, ROLE_SUPERVISOR)

MAX_TRANSFER_REASON_LENGTH = MAX_REASSIGNMENT_REASON_LENGTH


class CanTransferTickets(BasePermission):
    message = (
        "Only a Department Supervisor, Department Head or Administrator can transfer tickets."
    )

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) in TRANSFER_ROLES


def _model_for(kind):
    return Incident if kind == KIND_INCIDENT else ServiceRequest


def _ticket_number(kind, ticket):
    return (
        ticket.ticket_number if kind == KIND_INCIDENT else ticket.ticketNumber
    )


def _ticket_title(kind, ticket):
    if kind == KIND_INCIDENT:
        return ticket.title
    return ticket.title or ticket.category


def _name(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    full_name = profile.full_name if profile is not None else ""
    return full_name or user.get_username()


def _team_user_ids(campus_id, department_id, exclude_user_id=None):
    """Return the active officers and supervisors of one team."""

    if campus_id is None or department_id is None:
        return []
    if access.placements_enabled():
        holders = set()
        for role_code in (
            access.ROLE_OFFICER,
            access.ROLE_SUPERVISOR,
        ):
            holders.update(
                access.role_holders_q(
                    role_code,
                    department_id=department_id,
                    campus_id=campus_id,
                )
                .filter(user__is_active=True)
                .values_list("user_id", flat=True)
            )
        holders.discard(exclude_user_id)
        return sorted(holders)
    profiles = UserProfile.objects.filter(
        role__in=TEAM_ROLES,
        campus_id=campus_id,
        department_id=department_id,
        user__is_active=True,
    )
    if exclude_user_id is not None:
        profiles = profiles.exclude(user_id=exclude_user_id)
    return sorted(profiles.values_list("user_id", flat=True))


def _notify_team(user_ids, number, title, message):
    if not user_ids:
        return
    Notification.objects.bulk_create(
        [
            Notification(
                user_id=user_id,
                kind="ticket",
                title=title,
                message=message,
                ticket_number=number,
            )
            for user_id in user_ids
        ]
    )


def _destination(department, campus):
    """Return "Department, Campus" for the notification messages."""

    parts = [
        part
        for part in (
            department.name if department else "",
            campus.name if campus else "",
        )
        if part
    ]
    return ", ".join(parts)


class TransferTicketSerializer(serializers.Serializer):
    """Validate a transfer request against the ticket's existing routing."""

    department_id = serializers.IntegerField(min_value=1)
    campus_id = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(
        allow_blank=False,
        trim_whitespace=True,
        max_length=MAX_TRANSFER_REASON_LENGTH,
    )
    # Incidents must name a category and subcategory of the destination
    # department; service requests must name a service of it instead.
    category_id = serializers.IntegerField(min_value=1, required=False)
    subcategory_id = serializers.IntegerField(min_value=1, required=False)
    service_id = serializers.IntegerField(min_value=1, required=False)

    def validate_reason(self, value):
        if not value:
            raise serializers.ValidationError(
                "Enter a reason for transferring this ticket."
            )
        return value

    def validate(self, attrs):
        kind = self.context["kind"]
        ticket = self.context["ticket"]

        department = Department.objects.filter(
            pk=attrs["department_id"]
        ).first()
        if department is None:
            raise serializers.ValidationError(
                {"department_id": ["Select a valid destination department."]}
            )

        campus = Campus.objects.filter(pk=attrs["campus_id"]).first()
        if campus is None:
            raise serializers.ValidationError(
                {"campus_id": ["Select a valid destination campus."]}
            )

        department_changed = department.pk != ticket.department_id
        campus_changed = campus.pk != ticket.campus_id
        if not department_changed and not campus_changed:
            raise serializers.ValidationError(
                "The ticket is already in that department and campus."
            )

        attrs["department"] = department
        attrs["campus"] = campus
        attrs["category"] = None
        attrs["subcategory"] = None
        attrs["service"] = None

        if kind == KIND_INCIDENT:
            self._validate_incident(attrs, department, department_changed)
        else:
            self._validate_service(attrs, department, department_changed)

        return attrs

    @staticmethod
    def _validate_incident(attrs, department, department_changed):
        # An incident is routed by its category, so a new department needs a
        # category and subcategory that belong to that department.
        if attrs.get("service_id") is not None:
            raise serializers.ValidationError(
                {
                    "service_id": [
                        "A service does not apply to an incident ticket."
                    ]
                }
            )

        has_category = attrs.get("category_id") is not None
        has_subcategory = attrs.get("subcategory_id") is not None
        if has_category and not has_subcategory:
            raise serializers.ValidationError(
                {
                    "subcategory_id": [
                        "Choose a subcategory for the selected category."
                    ]
                }
            )
        if has_subcategory and not has_category:
            raise serializers.ValidationError(
                {
                    "category_id": [
                        "Choose a category for the selected subcategory."
                    ]
                }
            )

        category = None
        if has_category:
            category = Category.objects.filter(
                pk=attrs["category_id"]
            ).first()
            if category is None:
                raise serializers.ValidationError(
                    {"category_id": ["Select a valid destination category."]}
                )
            if category.department_id != department.pk:
                raise serializers.ValidationError(
                    {
                        "category_id": [
                            (
                            "The selected category does not belong to the "
                            "destination department."
                )
                        ]
                    }
                )

        subcategory = None
        if has_subcategory:
            subcategory = Subcategory.objects.filter(
                pk=attrs["subcategory_id"]
            ).first()
            if subcategory is None:
                raise serializers.ValidationError(
                    {
                        "subcategory_id": [
                            "Select a valid destination subcategory."
                        ]
                    }
                )
            if subcategory.category_id != category.pk:
                raise serializers.ValidationError(
                    {
                        "subcategory_id": [
                            (
                            "The selected subcategory does not belong to the "
                            "selected category."
                )
                        ]
                    }
                )

        if department_changed and category is None:
            raise serializers.ValidationError(
                {
                    "category_id": [
                        (
                        "Choose a destination category belonging to the new "
                        "department."
            )
                    ]
                }
            )

        attrs["category"] = category
        attrs["subcategory"] = subcategory

    @staticmethod
    def _validate_service(attrs, department, department_changed):
        # A service request is routed by its service, which also carries the
        # responsible department.
        for field in ("category_id", "subcategory_id"):
            if attrs.get(field) is not None:
                raise serializers.ValidationError(
                    {
                        field: [
                            "Categories apply to incident tickets only."
                        ]
                    }
                )

        service = None
        if attrs.get("service_id") is not None:
            service = Service.objects.filter(pk=attrs["service_id"]).first()
            if service is None:
                raise serializers.ValidationError(
                    {"service_id": ["Select a valid destination service."]}
                )
            if service.department_id != department.pk:
                raise serializers.ValidationError(
                    {
                        "service_id": [
                            (
                            "The selected service does not belong to the "
                            "destination department."
                )
                        ]
                    }
                )

        if department_changed and service is None:
            raise serializers.ValidationError(
                {
                    "service_id": [
                        (
                        "Choose a destination service belonging to the new "
                        "department."
            )
                    ]
                }
            )

        attrs["service"] = service


class TicketTransferView(APIView):
    permission_classes = [ISMPBearerRequired, CanTransferTickets]

    @extend_schema(
        tags=["Tickets"],
        summary="Transfer a ticket to another department or campus",
        description=(
            "Moves an incident or service request to another department, "
            "another campus, or both, and requires a reason. A department "
            "change must also name a category and subcategory of the new "
            "department (incidents) or a service of it (service requests). "
            "The previous technician assignment is released, the ticket "
            "returns to the destination queue, both teams are notified and "
            "each changed field is recorded in the ticket's audit history. "
            "When the subcategory changes, the incident priority, SLA text "
            "and SLA deadline are recalculated from the new subcategory."
        ),
        request=TransferTicketSerializer,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(
                description=(
                    "Invalid destination, missing reason, or a category, "
                    "subcategory or service that does not belong to the "
                    "destination department."
                )
            ),
            403: OpenApiResponse(
                description="Not a Department Supervisor or Administrator."
            ),
            404: OpenApiResponse(
                description="Ticket not found in the caller's scope."
            ),
            409: OpenApiResponse(
                description=(
                    "The ticket's status does not allow transfer, or it "
                    "changed while the transfer was in progress."
                )
            ),
        },
    )
    def post(self, request, ticket_number):
        scoped = get_queue_scope(request.user)
        if scoped is None:
            return Response(
                {"detail": "You cannot transfer tickets."},
                status=status.HTTP_403_FORBIDDEN,
            )
        scope = scoped[1]

        found = find_ticket(ticket_number.strip(), scope)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        kind, ticket = found

        if ticket.status not in REASSIGNABLE_STATUSES[kind]:
            return Response(
                {
                    "detail": UNASSIGNABLE_STATUSES.get(
                        ticket.status,
                        "This ticket's status does not allow transfer.",
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        serializer = TransferTicketSerializer(
            data=request.data,
            context={"kind": kind, "ticket": ticket},
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        model = _model_for(kind)
        now = timezone.now()
        number = _ticket_number(kind, ticket)
        title = _ticket_title(kind, ticket)
        actor_name = _name(request.user)
        reason = data["reason"]

        old_department = ticket.department
        old_campus = ticket.campus
        old_assignee = ticket.assigned_to
        old_department_id = ticket.department_id
        old_campus_id = ticket.campus_id
        old_category = ticket.category if kind == KIND_INCIDENT else None
        old_subcategory = (
            ticket.subcategory if kind == KIND_INCIDENT else None
        )
        old_service = ticket.service if kind == KIND_SERVICE else None

        new_department = data["department"]
        new_campus = data["campus"]
        new_category = data["category"]
        new_subcategory = data["subcategory"]
        new_service = data["service"]

        update_values = {
            "department_id": new_department.pk,
            "campus_id": new_campus.pk,
            # The team changed, so the previous technician is released and
            # the ticket waits in the destination queue.
            "assigned_to": None,
            "auto_assigned": False,
            "accepted_at": None,
            "routing_reason": "",
            UPDATED_FIELD[kind]: now,
        }

        if kind == KIND_INCIDENT:
            update_values.update(
                unpicked_since=now,
                unpicked_episode=F("unpicked_episode") + 1,
                sla_escalation_episode=F("sla_escalation_episode") + 1,
            )

        if kind == KIND_INCIDENT and new_subcategory is not None:
            new_priority, new_sla_text = determine_priority_and_sla(
                new_subcategory
            )
            update_values["category_id"] = new_category.pk
            update_values["subcategory_id"] = new_subcategory.pk
            update_values["priority"] = new_priority
            update_values["sla"] = new_sla_text
            update_values.update(
                change_priority_clock(
                    ticket, new_priority, now, category_id=new_category.pk
                )
            )
            update_values["sla_breach_at"] = None

        if kind == KIND_SERVICE and new_service is not None:
            update_values["service_id"] = new_service.pk

        with transaction.atomic():
            updated = (
                model.objects.filter(
                    pk=ticket.pk,
                    status=ticket.status,
                    department_id=old_department_id,
                    campus_id=old_campus_id,
                    deleted_at__isnull=True,
                ).update(**update_values)
            )
            if not updated:
                return Response(
                    {
                        "detail": (
                            "The ticket changed while the transfer was in "
                            "progress."
                        )
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            ticket.refresh_from_db()

            def audit(field, old_value, new_value):
                record_audit(
                    kind,
                    ticket,
                    request.user,
                    TicketAuditEntry.ACTION_TRANSFERRED,
                    field=field,
                    old_value=old_value,
                    new_value=new_value,
                    reason=reason,
                )

            if old_department_id != new_department.pk:
                audit(
                    "department",
                    old_department.name if old_department else "",
                    new_department.name,
                )
            if old_campus_id != new_campus.pk:
                audit(
                    "campus",
                    old_campus.name if old_campus else "",
                    new_campus.name,
                )
            if kind == KIND_INCIDENT and new_subcategory is not None:
                if old_category is None or old_category.pk != new_category.pk:
                    audit(
                        "category",
                        old_category.name if old_category else "",
                        new_category.name,
                    )
                if (
                    old_subcategory is None
                    or old_subcategory.pk != new_subcategory.pk
                ):
                    audit(
                        "subcategory",
                        old_subcategory.name if old_subcategory else "",
                        new_subcategory.name,
                    )
            if (
                kind == KIND_SERVICE
                and new_service is not None
                and (old_service is None or old_service.pk != new_service.pk)
            ):
                audit(
                    "service",
                    old_service.name if old_service else "",
                    new_service.name,
                )
            if old_assignee is not None:
                audit("assigned_to", _name(old_assignee), "")

            clear_suggested(ticket)

            old_destination = _destination(old_department, old_campus)
            new_destination = _destination(new_department, new_campus)

            _notify_team(
                _team_user_ids(
                    old_campus_id, old_department_id, request.user.pk
                ),
                number,
                f"Ticket {number} was transferred away",
                (
                    f'"{title}" was transferred from {old_destination} to '
                    f"{new_destination} by {actor_name}. Reason: {reason}"
                ),
            )
            _notify_team(
                _team_user_ids(
                    new_campus.pk, new_department.pk, request.user.pk
                ),
                number,
                f"Ticket {number} was transferred to you",
                (
                    f'"{title}" was transferred from {old_destination} to '
                    f"{new_destination} by {actor_name}. Reason: {reason}"
                ),
            )
            announce_transfer(
                kind,
                ticket,
                request.user,
                f"from {old_destination} to {new_destination}",
                reason,
                previous_assignee=old_assignee,
                new_team=list(
                    get_user_model().objects.filter(
                        pk__in=_team_user_ids(
                            new_campus.pk, new_department.pk, request.user.pk
                        ),
                        is_active=True,
                    )
                ),
            )

        return Response(
            {
                "ticket_number": _ticket_number(kind, ticket),
                "kind": kind,
                "status": ticket.status,
                "department_id": ticket.department_id,
                "department_name": new_department.name,
                "campus_id": ticket.campus_id,
                "campus_name": new_campus.name,
                "assigned_to_id": ticket.assigned_to_id,
                "assigned_to_name": _name(ticket.assigned_to),
                "sla_due_at": (
                    ticket.sla_due_at if kind == KIND_INCIDENT else None
                ),
                "last_updated": getattr(ticket, UPDATED_FIELD[kind]),
            }
        )
