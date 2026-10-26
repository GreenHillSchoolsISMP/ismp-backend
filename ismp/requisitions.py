"""Purchase requisitions raised from a ticket (CA-05).

GET  technician/tickets/<ticket_number>/requisitions/  lists a ticket's
     requisitions, newest first.
POST technician/tickets/<ticket_number>/requisitions/  raises one.

Raising a requisition saves it as Pending Approval, routed to the Campus Lead
(Department Supervisor) of the ticket's campus and department, and moves the
ticket to Pending Parts. Like the queue (CA-01), status updates (CA-03) and
work notes (CA-04), it uses ``request.user`` and the role, campus and
department on the officer's UserProfile.

Approving or rejecting a requisition is a separate story.
"""

from decimal import Decimal

from django.db import IntegrityError, transaction
from drf_spectacular.utils import (
    OpenApiResponse,
    extend_schema,
    extend_schema_field,
)
from rest_framework import serializers, status
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView
from ismp.accounts import create_approval_request_notification
from ismp.campus_queue import ROLE_OFFICER, ROLE_SUPERVISOR, get_queue_scope
from ismp.capital import is_capital
from ismp.models import PurchaseRequisition, UserProfile


from ismp.ticket_status import (
    KIND_INCIDENT,
    LOCKED_STATUSES,
    RESOLVED,
    UPDATED_FIELD,
    find_ticket,
    notify_requester,
)

# Widen this set if supervisors or administrators should raise them too.
REQUISITION_CREATE_ROLES = {ROLE_OFFICER}

PENDING_PARTS = "PENDING_PARTS"

# Statuses a ticket cannot have a new requisition raised on.
BLOCKED_STATUSES = {
    **LOCKED_STATUSES,
    RESOLVED: "A resolved ticket cannot take new requisitions.",
}


def display_name(user):
    if user is None:
        return ""
    # A user without a profile has no ``profile`` attribute at all.
    profile = getattr(user, "profile", None)
    full_name = profile.full_name if profile is not None else ""
    return full_name or user.get_username()

def notify_supervisors(kind, ticket, requisition):
    """Alert the Campus Leads who can decide this requisition.

    Campus Leads are the active Department Supervisors of the ticket's
    campus and department. Nobody in scope is fine: the requisition is
    still raised.
    """

    if kind == KIND_INCIDENT:
        number, title = ticket.ticket_number, ticket.title
    else:
        number, title = ticket.ticketNumber, ticket.title or ticket.category

    supervisors = UserProfile.objects.filter(
        role=ROLE_SUPERVISOR,
        campus=requisition.campus,
        department=requisition.department,
        user__is_active=True,
    ).select_related("user")

    for profile in supervisors:
        create_approval_request_notification(
            user=profile.user,
            ticket_number=number,
            ticket_title=title,
            item=requisition.item,
            quantity=requisition.quantity,
            estimated_cost=requisition.estimated_cost,
            requested_by=display_name(requisition.requested_by),
        )


class CanUseRequisitions(BasePermission):
    """Any queue role can read requisitions; only officers can raise them."""

    message = "You do not have access to purchase requisitions."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        if scope is None:
            return False
        if request.method in SAFE_METHODS:
            return True
        return scope[0].role in REQUISITION_CREATE_ROLES


class RequisitionSerializer(serializers.ModelSerializer):
    item = serializers.CharField(
        max_length=200,
        error_messages={
            "blank": "Enter the item.",
            "required": "Enter the item.",
        },
    )
    quantity = serializers.IntegerField(
        min_value=1,
        max_value=100000,
        error_messages={
            "required": "Enter a quantity.",
            "invalid": "Quantity must be a whole number.",
            "min_value": "Quantity must be at least 1.",
        },
    )
    estimated_cost = serializers.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        error_messages={
            "required": "Enter the estimated cost.",
            "invalid": "Enter the cost as a number.",
            "min_value": "Cost must be greater than zero.",
        },
    )
    justification = serializers.CharField(
        max_length=2000,
        error_messages={
            "blank": "Enter a justification.",
            "required": "Enter a justification.",
        },
    )
    status_label = serializers.SerializerMethodField()
    routed_to_role = serializers.SerializerMethodField()
    ticket_status = serializers.SerializerMethodField()
    requested_by_id = serializers.IntegerField(read_only=True, allow_null=True)
    requested_by_name = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseRequisition
        fields = [
            "id",
            "item",
            "quantity",
            "estimated_cost",
            "is_capital",
            "justification",
            "status",
            "status_label",
            "routed_to_role",
            "ticket_status",
            "requested_by_id",
            "requested_by_name",
            "created_at",
        ]
        read_only_fields = ["id", "status", "is_capital", "created_at"]

    @extend_schema_field(serializers.CharField())
    def get_status_label(self, obj):
        return obj.get_status_display()

    @extend_schema_field(serializers.CharField())
    def get_routed_to_role(self, obj):
        return ROLE_SUPERVISOR

    @extend_schema_field(serializers.CharField())
    def get_ticket_status(self, obj):
        ticket = obj.incident or obj.service_request
        return ticket.status

    @extend_schema_field(serializers.CharField())
    def get_requested_by_name(self, obj):
        return display_name(obj.requested_by)


class TicketRequisitionView(APIView):
    permission_classes = [CanUseRequisitions]

    def _find_ticket(self, request, ticket_number):
        _, scope = get_queue_scope(request.user)
        return find_ticket(ticket_number.strip(), scope)

    @extend_schema(
        tags=["Tickets"],
        summary="List a ticket's purchase requisitions",
        responses={
            200: RequisitionSerializer(many=True),
            403: OpenApiResponse(
                description="Not a member of the campus department team."
            ),
            404: OpenApiResponse(
                description=(
                    "No such ticket in the user's campus and department."
                )
            ),
        },
    )
    def get(self, request, ticket_number):
        found = self._find_ticket(request, ticket_number)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        _, ticket = found

        requisitions = ticket.requisitions.select_related(
            "incident", "service_request", "requested_by__profile"
        )
        return Response(RequisitionSerializer(requisitions, many=True).data)

    @extend_schema(
        tags=["Tickets"],
        summary=(
            "Raise a purchase requisition and set the ticket to Pending "
            "Parts (Campus Action Officer)"
        ),
        request=RequisitionSerializer,
        responses={
            201: RequisitionSerializer,
            400: OpenApiResponse(
                description="A required field is missing or invalid."
            ),
            403: OpenApiResponse(description="Not a Campus Action Officer."),
            404: OpenApiResponse(
                description=(
                    "No such ticket in the officer's campus and department."
                )
            ),
            409: OpenApiResponse(
                description=(
                    "The ticket is closed, resolved or awaiting approval, "
                    "or it already has a requisition waiting for approval."
                )
            ),
        },
    )
    def post(self, request, ticket_number):
        found = self._find_ticket(request, ticket_number)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        kind, ticket = found

        serializer = RequisitionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        old_status = ticket.status
        if old_status in BLOCKED_STATUSES:
            return Response(
                {"detail": BLOCKED_STATUSES[old_status]},
                status=status.HTTP_409_CONFLICT,
            )

        pending = ticket.requisitions.filter(
            status=PurchaseRequisition.STATUS_PENDING
        )
        if pending.exists():
            return Response(
                {
                    "detail": (
                        "This ticket already has a requisition waiting "
                        "for approval."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        owner = (
            {"incident": ticket}
            if kind == KIND_INCIDENT
            else {"service_request": ticket}
        )

        # The status change, its notification and the requisition succeed
        # or fail together.
        try:
            with transaction.atomic():
                if old_status != PENDING_PARTS:
                    ticket.status = PENDING_PARTS
                    # auto_now fields only refresh when listed here.
                    ticket.save(
                        update_fields=["status", UPDATED_FIELD[kind]]
                    )
                    notify_requester(kind, ticket, PENDING_PARTS, "")
                requisition = serializer.save(
                    requested_by=request.user,
                    is_capital=is_capital(
                        serializer.validated_data["estimated_cost"]
                    ),
                    campus=ticket.campus,
                    department=ticket.department,
                    **owner,
                )
                '''Campus Leads in scope are notified in the same transaction'''
                notify_supervisors(kind, ticket, requisition)
        except IntegrityError:
            # Two requests raced past the check above.
            return Response(
                {
                    "detail": (
                        "This ticket already has a requisition waiting "
                        "for approval."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            RequisitionSerializer(requisition).data,
            status=status.HTTP_201_CREATED,
        )