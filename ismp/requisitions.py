"""Purchase requisitions raised from a ticket (CA-05).

GET  technician/tickets/<ticket_number>/requisitions/  lists a ticket's
     requisitions, newest first.
POST technician/tickets/<ticket_number>/requisitions/  raises one.

Raising a requisition saves it as Pending Approval, routed to the Campus Lead
(Department Supervisor) of the ticket's campus and department, and moves the
ticket to Pending Parts. Like the queue (CA-01), status updates (CA-03) and
work notes (CA-04), it uses ``request.user`` and the role, campus and
department on the officer's UserProfile.

Department Supervisors can review pending requisitions in their campus and
department. Approval remains disabled until management configures its limit.
"""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import (
    OpenApiResponse,
    extend_schema,
    extend_schema_field,
)
from rest_framework import serializers, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.accounts import (
    create_approval_request_notification,
    create_requisition_decision_notification,
)
from ismp.audit import (
    MAX_HOLD_REASON_LENGTH,
    record_audit,
    record_status_change,
    validate_status_transition_reason,
)
from ismp.campus_queue import ROLE_OFFICER, ROLE_SUPERVISOR, get_queue_scope, role_for
from ismp.capital import is_capital
from ismp.models import (
    PurchaseRequisition,
    PurchaseRequisitionAuditEntry,
    TicketAuditEntry,
    UserProfile,
)
from ismp.oidc_auth import ISMPBearerRequired
from ismp.sla_clock import transition_clock
from ismp.sla_service import transition_service_clock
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


def _supervisor_ids(campus_id, department_id):
    """Who holds Department Supervisor there *now*.

    Mirrors ``ismp.tiers``: while the placements engine is off the profile
    columns are all there is, and while it is on the answer comes from live
    placements. That difference matters here -- a Supervisor whose profile
    still names the campus they used to run must not be alerted about a
    requisition raised somewhere they no longer work.
    """

    if access.placements_enabled():
        code = access.role_code_for_label(ROLE_SUPERVISOR)
        if code is None:  # pragma: no cover - the label is fixed
            return []
        return access.role_holders_q(
            code, department_id=department_id, campus_id=campus_id
        ).filter(user__is_active=True).values_list("user_id", flat=True)

    return UserProfile.objects.filter(
        role=ROLE_SUPERVISOR,
        campus_id=campus_id,
        department_id=department_id,
        user__is_active=True,
    ).values_list("user_id", flat=True)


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

    User = get_user_model()
    supervisors = User.objects.filter(
        pk__in=_supervisor_ids(requisition.campus_id, requisition.department_id)
    )

    for user in supervisors:
        create_approval_request_notification(
            user=user,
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
        return role_for(request.user) in REQUISITION_CREATE_ROLES


class CanReviewRequisitions(BasePermission):
    message = "Only a Department Supervisor can review purchase requisitions."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) == ROLE_SUPERVISOR


class RequisitionSerializer(serializers.ModelSerializer):
    hold_reason = serializers.CharField(
        required=False,
        write_only=True,
        allow_blank=True,
        max_length=MAX_HOLD_REASON_LENGTH,
        trim_whitespace=True,
    )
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
            "hold_reason",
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

    def validate(self, attrs):
        if self.context.get("hold_reason_required", True):
            try:
                attrs["hold_reason"] = validate_status_transition_reason(
                    self.context.get("old_status"),
                    PENDING_PARTS,
                    attrs.get("hold_reason", ""),
                )
            except ValueError as error:
                raise serializers.ValidationError(
                    {"hold_reason": [str(error)]}
                ) from error
        else:
            attrs["hold_reason"] = ""
        return attrs


class PendingRequisitionSerializer(serializers.ModelSerializer):
    ticket_number = serializers.SerializerMethodField()
    ticket_title = serializers.SerializerMethodField()
    requested_by_id = serializers.IntegerField(read_only=True, allow_null=True)
    requested_by_name = serializers.SerializerMethodField()
    status_label = serializers.CharField(
        source="get_status_display",
        read_only=True,
    )

    class Meta:
        model = PurchaseRequisition
        fields = [
            "id",
            "ticket_number",
            "ticket_title",
            "item",
            "quantity",
            "estimated_cost",
            "justification",
            "status",
            "status_label",
            "requested_by_id",
            "requested_by_name",
            "created_at",
        ]

    @extend_schema_field(serializers.CharField())
    def get_ticket_number(self, obj):
        ticket = obj.incident or obj.service_request
        return (
            ticket.ticket_number
            if obj.incident_id
            else ticket.ticketNumber
        )

    @extend_schema_field(serializers.CharField())
    def get_ticket_title(self, obj):
        if obj.incident_id:
            return obj.incident.title
        ticket = obj.service_request
        return ticket.title or ticket.category

    @extend_schema_field(serializers.CharField())
    def get_requested_by_name(self, obj):
        return display_name(obj.requested_by)


class RequisitionPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100


class RequisitionDecisionSerializer(serializers.Serializer):
    action = serializers.ChoiceField(
        choices=(("APPROVE", "Approve"), ("REJECT", "Reject"))
    )
    reason = serializers.CharField(
        required=False,
        allow_blank=False,
        trim_whitespace=True,
        max_length=2000,
    )

    def validate(self, attrs):
        if attrs["action"] == "REJECT" and not attrs.get("reason"):
            raise serializers.ValidationError(
                {"reason": ["Enter a reason for rejecting this requisition."]}
            )
        return attrs


def _scope_condition(scope):
    """The acting scope as a filter a requisition can answer.

    A requisition records the campus and department copied from its ticket and
    nothing else. So the scope dict can be used directly -- except for a
    school-scoped placement, which cannot be expressed against a record with no
    school. Decision 19 says such a placement does not cover such a record, so
    the answer is "nothing" rather than a filter that quietly matches more.

    ``None`` means "could not be expressed"; an empty ``Q()`` means "everything
    in this campus and department", which is what an Administrator gets.
    """

    if any(key.startswith("school_id") for key in scope):
        return None
    return Q(**scope)


class PendingRequisitionQueueView(APIView):
    permission_classes = [ISMPBearerRequired, CanReviewRequisitions]

    @extend_schema(
        tags=["Requisitions"],
        summary="List pending requisitions for the Department Supervisor",
        responses={200: PendingRequisitionSerializer(many=True)},
    )
    def get(self, request):
        _, scope = get_queue_scope(request.user)
        condition = _scope_condition(scope)
        if condition is None:
            return Response([])
        queryset = (
            PurchaseRequisition.objects.filter(
                condition,
                status=PurchaseRequisition.STATUS_PENDING,
            )
            .select_related(
                "incident",
                "service_request",
                "requested_by__profile",
            )
            .order_by("-created_at", "-id")
        )
        paginator = RequisitionPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        serializer = PendingRequisitionSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


def configured_approval_limit(requisition):
    """Return the configured limit, or None until management sets policy."""

    return None # noqa: RET501


class RequisitionDecisionView(APIView):
    permission_classes = [ISMPBearerRequired, CanReviewRequisitions]

    @extend_schema(
        tags=["Requisitions"],
        summary="Approve or reject a pending purchase requisition",
        request=RequisitionDecisionSerializer,
        responses={
            200: OpenApiResponse(description="Requisition decision recorded."),
            400: OpenApiResponse(description="Invalid action or rejection reason."),
            403: OpenApiResponse(description="Not a Department Supervisor."),
            404: OpenApiResponse(description="Requisition not found in scope."),
            409: OpenApiResponse(
                description="Already decided or approval policy is unconfigured."
            ),
        },
    )
    def post(self, request, pk):
        serializer = RequisitionDecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        action = serializer.validated_data["action"]
        reason = serializer.validated_data.get("reason", "")
        _, scope = get_queue_scope(request.user)
        condition = _scope_condition(scope)
        if condition is None:
            return Response(
                {"detail": "Requisition not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        base_queryset = PurchaseRequisition.objects.filter(condition, pk=pk)

        with transaction.atomic():
            requisition = (
                base_queryset.select_for_update(of=("self",))
                .select_related("incident", "service_request", "requested_by")
                .first()
            )
            if requisition is None:
                return Response(
                    {"detail": "Requisition not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if requisition.status != PurchaseRequisition.STATUS_PENDING:
                return Response(
                    {"detail": "This requisition has already been decided."},
                    status=status.HTTP_409_CONFLICT,
                )

            if action == "APPROVE":
                limit = configured_approval_limit(requisition)
                if limit is None:
                    return Response(
                        {
                            "detail": (
                                "Approval is unavailable until management "
                                "configures the requisition approval limit."
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                if requisition.estimated_cost > limit:
                    return Response(
                        {
                            "detail": (
                                "This requisition exceeds the supervisor's "
                                "approval limit and cannot be approved here."
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                new_status = PurchaseRequisition.STATUS_APPROVED
                audit_action = PurchaseRequisitionAuditEntry.ACTION_APPROVED
            else:
                new_status = PurchaseRequisition.STATUS_REJECTED
                audit_action = PurchaseRequisitionAuditEntry.ACTION_REJECTED

            updated = base_queryset.filter(
                status=PurchaseRequisition.STATUS_PENDING
            ).update(status=new_status)
            if not updated:
                return Response(
                    {"detail": "This requisition has already been decided."},
                    status=status.HTTP_409_CONFLICT,
                )

            entry = PurchaseRequisitionAuditEntry.objects.create(
                requisition=requisition,
                actor=request.user,
                action=audit_action,
                reason=reason,
            )

            record_audit(
                "incident" if requisition.incident_id else "service",
                requisition.incident or requisition.service_request,
                request.user,
                (
                    TicketAuditEntry.ACTION_REQUISITION_APPROVED
                    if action == "APPROVE"
                    else TicketAuditEntry.ACTION_REQUISITION_REJECTED
                ),
                field="requisition",
                old_value=PurchaseRequisition.STATUS_PENDING,
                new_value=new_status,
                reason=reason,
            )

            if requisition.requested_by is not None:
                ticket_number = (
                    requisition.incident.ticket_number
                    if requisition.incident_id
                    else requisition.service_request.ticketNumber
                )
                create_requisition_decision_notification(
                    user=requisition.requested_by,
                    ticket_number=ticket_number,
                    requisition_id=requisition.pk,
                    item=requisition.item,
                    estimated_cost=requisition.estimated_cost,
                    decision=new_status,
                    reason=reason,
                )

        return Response(
            {
                "id": requisition.pk,
                "status": new_status,
                "decision": audit_action,
                "decided_by_id": request.user.pk,
                "decided_by_name": display_name(request.user),
                "decided_at": entry.created_at,
                "rejection_reason": reason if action == "REJECT" else "",
            }
        )


class TicketRequisitionView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRequisitions]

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
            "Parts (Action Officer)"
        ),
        request=RequisitionSerializer,
        responses={
            201: RequisitionSerializer,
            400: OpenApiResponse(
                description="A required field is missing or invalid."
            ),
            403: OpenApiResponse(description="Not an Action Officer."),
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

        old_status = ticket.status
        serializer = RequisitionSerializer(
            data=request.data,
            context={
                "old_status": old_status,
                "hold_reason_required": old_status not in BLOCKED_STATUSES,
            },
        )
        serializer.is_valid(raise_exception=True)

        hold_reason = serializer.validated_data.pop("hold_reason", "")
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
                    transitioned_at = timezone.now()
                    clock = (
                        transition_clock
                        if kind == KIND_INCIDENT
                        else transition_service_clock
                    )
                    clock_updates = clock(
                        ticket, old_status, PENDING_PARTS, transitioned_at
                    )
                    
                    ticket.status = PENDING_PARTS
                    for field, value in clock_updates.items():
                        setattr(ticket, field, value)
                    # auto_now fields only refresh when listed here.
                    ticket.save(
                        update_fields=[
                            "status",
                            UPDATED_FIELD[kind],
                            *clock_updates,
                        ]
                    )
                    record_status_change(
                        kind,
                        ticket,
                        request.user,
                        old_status,
                        PENDING_PARTS,
                        getattr(ticket, UPDATED_FIELD[kind]),
                        requester_visible_reason=hold_reason,
                    )
                    notify_requester(
                        kind,
                        ticket,
                        PENDING_PARTS,
                        "",
                        transition_at=getattr(
                            ticket,
                            UPDATED_FIELD[kind],
                        ),
                    )
                requisition = serializer.save(
                    requested_by=request.user,
                    is_capital=is_capital(
                        serializer.validated_data["estimated_cost"]
                    ),
                    campus=ticket.campus,
                    department=ticket.department,
                    **owner,
                )

                record_audit(
                    kind,
                    ticket,
                    request.user,
                    TicketAuditEntry.ACTION_REQUISITION_RAISED,
                    field="requisition",
                    new_value=(
                        f"#{requisition.pk}: {requisition.item} "
                        f"x{requisition.quantity}, "
                        f"est. cost {requisition.estimated_cost}"
                    ),
                    reason=requisition.justification,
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