"""The delivery steps of a service request (officer actions).

POST technician/tickets/<ticket_number>/lifecycle/ takes one of these actions:

* ``approve``  - the request will be provided. Starts the work. The officer
  says what they will offer (the item and quantity, the times, a message) and
  the requester is emailed the details and who to contact.
* ``forward_procurement`` - the request needs something bought. The requester
  is emailed the link to the procurement system and the request closes.
* ``decline``  - it will not be provided. A reason is required and the
  requester is told. The request closes.
* ``provide``  - the item or service has been handed over or delivered.
* ``complete`` - it is done, and for a borrowed item it has come back. A
  summary (for example the condition on return) is required. The request is
  resolved and the requester confirms it, or it closes by itself, exactly as
  any resolved request does.

Who may act, and on which requests, is the same as for status updates: the
roles in ``STATUS_UPDATE_ROLES``, on requests in their own campus and
department queue. Only service requests have these steps.
"""

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.audit import record_audit, record_status_change
from ismp.booking_availability import waiting_requests
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    _serialize_service,
    get_queue_scope,
    role_for,
)
from ismp.models import (
    Notification,
    Resource,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.oidc_auth import ISMPBearerRequired
from ismp.request_stage import (
    APPROVED,
    COMPLETED,
    DECLINED,
    PENDING,
    PROVIDED,
    lifecycle_stage,
)
from ismp.resource_allocation import (
    CONDITIONS,
    clash_summary,
    clashing_allocations,
    current_allocation,
    free_units,
    give_back,
    is_borrowed,
    issue,
    needs_stock,
    peak_holds,
    release,
    requested_quantity,
    requested_window,
    reserve,
    returns_nothing,
    suggest_resource,
    usable_units,
)
from ismp.service_review import (
    asked_summary,
    build_offer,
    effective_kind,
    officer_schedule,
    provider_details,
)
from ismp.sla_service import transition_service_clock
from ismp.ticket_closure import close_ticket
from ismp.ticket_status import (
    KIND_SERVICE,
    LOCKED_STATUSES,
    MAX_SUMMARY_LENGTH,
    NOT_STARTED_STATUSES,
    PICK_FIRST_MESSAGE,
    STATUS_UPDATE_ROLES,
    apply_status_transition,
    find_ticket,
)

# The people who can move a request along. Department heads are here as well
# as the status roles: they approve over capacity when a request needs it.
LIFECYCLE_ROLES = STATUS_UPDATE_ROLES | {ROLE_DEPARTMENT_HEAD}


class CanActOnRequests(BasePermission):
    message = (
        "Only an Action Officer, Department Supervisor, Department Head "
        "or Administrator can approve, provide or complete a request."
    )

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) in LIFECYCLE_ROLES


ACTION_APPROVE = "approve"
ACTION_DECLINE = "decline"
ACTION_PROVIDE = "provide"
ACTION_COMPLETE = "complete"
ACTION_FORWARD = "forward_procurement"
ACTIONS = (ACTION_APPROVE, ACTION_DECLINE, ACTION_PROVIDE, ACTION_COMPLETE, ACTION_FORWARD)

MAX_REASON_LENGTH = 1000

# The stages a request must be in for each action.
ALLOWED_STAGES = {
    ACTION_APPROVE: {PENDING},
    ACTION_DECLINE: {PENDING, APPROVED},
    ACTION_PROVIDE: {APPROVED},
    ACTION_COMPLETE: {APPROVED, PROVIDED},
    ACTION_FORWARD: {PENDING, APPROVED},
}

STAGE_REFUSALS = {
    DECLINED: "This request was declined.",
    COMPLETED: "This request is already completed.",
    PROVIDED: "This request has already been provided.",
    APPROVED: "This request has already been approved.",
    PENDING: "Approve this request first.",
}


class LifecycleRefused(Exception):
    """An action that cannot be done now; ``response`` says why."""

    def __init__(self, detail, code=status.HTTP_409_CONFLICT, field=None, extra=None):
        super().__init__(detail)
        body = {field: [detail]} if field else {"detail": detail}
        if extra:
            body.update(extra)
        self.response = Response(body, status=code)


class RequestLifecycleSerializer(serializers.Serializer):
    action = serializers.ChoiceField(
        choices=ACTIONS,
        error_messages={
            "invalid_choice": "Action must be one of: approve, decline, provide, complete, forward_procurement."
        },
    )
    reason = serializers.CharField(
        required=False, allow_blank=True, max_length=MAX_REASON_LENGTH
    )
    summary = serializers.CharField(
        required=False, allow_blank=True, max_length=MAX_SUMMARY_LENGTH
    )
    # Approving a borrowed item: which stock it comes from and how much.
    resource = serializers.IntegerField(required=False, allow_null=True)
    quantity = serializers.IntegerField(required=False, min_value=1, max_value=1_000_000)
    untracked = serializers.BooleanField(required=False, default=False)
    override_reason = serializers.CharField(
        required=False, allow_blank=True, max_length=MAX_REASON_LENGTH
    )
    # What the officer offers: a different time for a booking, the times they
    # will do the work, and a message the requester will read.
    starts_at = serializers.DateTimeField(required=False, allow_null=True)
    ends_at = serializers.DateTimeField(required=False, allow_null=True)
    scheduled_start = serializers.DateTimeField(required=False, allow_null=True)
    scheduled_end = serializers.DateTimeField(required=False, allow_null=True)
    message = serializers.CharField(required=False, allow_blank=True, max_length=MAX_REASON_LENGTH)
    # Completing a loan: what condition it came back in.
    condition = serializers.ChoiceField(
        choices=sorted(CONDITIONS), required=False, allow_blank=True
    )

    def validate(self, attrs):
        action = attrs["action"]
        reason = (attrs.get("reason") or "").strip()
        summary = (attrs.get("summary") or "").strip()
        if action == ACTION_DECLINE and not reason:
            raise serializers.ValidationError(
                {"reason": ["Say why this request is declined."]}
            )
        if action == ACTION_FORWARD and not reason:
            raise serializers.ValidationError(
                {"reason": ["Say why this is being sent to procurement."]}
            )
        if action == ACTION_COMPLETE and not summary:
            raise serializers.ValidationError(
                {"summary": ["Enter a summary before completing this request."]}
            )
        attrs["reason"] = reason
        attrs["summary"] = summary
        attrs["override_reason"] = (attrs.get("override_reason") or "").strip()
        attrs["message"] = (attrs.get("message") or "").strip()
        for first, last in (("starts_at", "ends_at"), ("scheduled_start", "scheduled_end")):
            if attrs.get(first) and attrs.get(last) and attrs[last] <= attrs[first]:
                raise serializers.ValidationError({last: ["The end must be after the start."]})
        return attrs


def _tell_requester(ticket, title, message):
    """An in-app notice to the requester, unless they turned updates off."""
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
    Notification.objects.create(
        user=owner,
        kind="ticket",
        title=title,
        message=message,
        ticket_number=ticket.ticketNumber or "",
    )


def _check_can_act(ticket, action):
    if ticket.status == "CLOSED" and ticket.declined_at is None:
        raise LifecycleRefused(LOCKED_STATUSES["CLOSED"])
    if ticket.status in LOCKED_STATUSES and ticket.status != "CLOSED":
        raise LifecycleRefused(LOCKED_STATUSES[ticket.status])
    stage = lifecycle_stage(ticket)
    if stage not in ALLOWED_STAGES[action]:
        raise LifecycleRefused(STAGE_REFUSALS[stage])
    if ticket.assigned_to_id is None or ticket.accepted_at is None:
        raise LifecycleRefused(PICK_FIRST_MESSAGE)


OVERRIDE_ROLES = {ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD}


def _role_of(user):
    profile = getattr(user, "profile", None)
    return profile.role if profile is not None else ""


def _stock_for(ticket):
    """The active resources of the request's department on its campus."""
    return Resource.objects.filter(
        department_id=ticket.department_id,
        campus_id=ticket.campus_id,
        is_active=True,
    )


def _plan_reservation(user, ticket, data):
    """Check a borrowed item against the register and reserve it.

    Returns ``(sentence, reserved)``: a sentence for the request's history
    (or None when nothing is tracked) and what was set aside (or None).
    Raises ``LifecycleRefused`` when the stock cannot cover it.
    """
    resource_id = data.get("resource")
    untracked = data.get("untracked", False)
    stock = _stock_for(ticket)

    if not resource_id:
        wants = needs_stock(ticket, list(stock))
        if untracked or not wants or not stock.exists():
            return ("Not tracked in the register." if (untracked and wants) else None), None
        raise LifecycleRefused(
            "Choose which resource this comes from, or say it is not tracked in the register.",
            code=status.HTTP_400_BAD_REQUEST,
            field="resource",
        )

    resource = (
        Resource.objects.select_for_update().filter(pk=resource_id, is_active=True).first()
    )
    if (
        resource is None
        or resource.department_id != ticket.department_id
        or resource.campus_id != ticket.campus_id
    ):
        raise LifecycleRefused(
            "That resource is not on this request's campus and department.",
            code=status.HTTP_400_BAD_REQUEST,
            field="resource",
        )

    # A venue or a team is booked as one; stock is counted by the piece.
    quantity = data.get("quantity") or (1 if resource.is_bookable else requested_quantity(ticket))
    if quantity is None:
        raise LifecycleRefused(
            "Enter how many units to set aside.",
            code=status.HTTP_400_BAD_REQUEST,
            field="quantity",
        )
    asked_start, asked_end = requested_window(ticket)
    # The officer may offer different times from the ones asked for.
    start = data.get("starts_at") or asked_start
    end = data.get("ends_at") or asked_end
    reserve_from = start or timezone.now()
    free = free_units(resource, reserve_from, end)
    override_reason = data.get("override_reason", "")
    held = lambda: { 
        "name": resource.name,
        "code": resource.code,
        "quantity": quantity,
        "starts_at": reserve_from,
        "ends_at": end,
    }

    if quantity > free:
        role = _role_of(user)
        capacity = {
            "resource": resource.name,
            "asked": quantity,
            "free": free,
            "usable": usable_units(resource),
            "held": peak_holds(resource, reserve_from, end),
            "can_override": role in OVERRIDE_ROLES,
        }
        if resource.is_bookable:
            capacity["clashes"] = clash_summary(clashing_allocations(resource, reserve_from, end))
        if not override_reason:
            message = (
                f"{resource.name} is already booked at those times."
                if resource.is_bookable
                else f"Only {free} of {usable_units(resource)} {resource.name} are free for "
                f"those dates, and {quantity} were asked for."
            )
            raise LifecycleRefused(message, extra={"capacity": capacity})
        if role not in OVERRIDE_ROLES:
            raise LifecycleRefused(
                "Only an administrator or a department head can approve more than is free.",
                code=status.HTTP_403_FORBIDDEN,
                extra={"capacity": capacity},
            )
        reserve(
            resource, ticket, user, quantity, reserve_from, end,
            override_reason=override_reason, overridden_by=user,
        )
        return (
            f"Reserved {quantity} x {resource.name} ({resource.code}) over capacity "
            f"({free} free): {override_reason}"
        ), held()

    reserve(resource, ticket, user, quantity, reserve_from, end)
    return f"Reserved {quantity} x {resource.name} ({resource.code}).", held()


def _approve(user, ticket, now, data=None):
    data = data or {}
    note, reserved = _plan_reservation(user, ticket, data)
    kind = effective_kind(ticket, _stock_for(ticket))
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        approved_at=now,
        approved_by=user,
        updatedAt=now,
        offer=build_offer(ticket, kind, reserved, data),
        scheduled_start=data.get("scheduled_start"),
        scheduled_end=data.get("scheduled_end"),
    )
    ticket.refresh_from_db()
    if ticket.status in NOT_STARTED_STATUSES:
        conflict = apply_status_transition(
            user, KIND_SERVICE, ticket, ticket.status, "IN_PROGRESS"
        )
        if conflict is not None:
            raise LifecycleRefused(conflict.data["detail"])
    entry = record_audit(
        KIND_SERVICE,
        ticket,
        user,
        TicketAuditEntry.ACTION_REQUEST_APPROVED,
        reason=note or "",
        created_at=now,
    )
    _tell_requester(
        ticket,
        f"Request {ticket.ticketNumber} was approved",
        f'"{ticket.title or ticket.category}" was approved and will be provided.',
    )
    # The requester is emailed what was offered and who to contact.
    from ismp.requester_email import notify_requester_status_change

    notify_requester_status_change(KIND_SERVICE, ticket, entry)


def _decline(user, ticket, now, reason):
    old_status = ticket.status
    clock_updates = transition_service_clock(ticket, old_status, "CLOSED", now)
    changed = ServiceRequest.objects.filter(
        pk=ticket.pk, status=old_status, deleted_at__isnull=True
    ).update(
        status="CLOSED",
        closed_at=now,
        updatedAt=now,
        declined_at=now,
        declined_by=user,
        decline_reason=reason,
        **clock_updates,
    )
    if not changed:
        raise LifecycleRefused(
            "The request changed while this was in progress. Try again."
        )
    ticket.refresh_from_db()
    release(ticket)
    record_status_change(KIND_SERVICE, ticket, user, old_status, "CLOSED", now)
    record_audit(
        KIND_SERVICE,
        ticket,
        user,
        TicketAuditEntry.ACTION_REQUEST_DECLINED,
        field="status",
        old_value=old_status,
        new_value="CLOSED",
        reason=reason,
        created_at=now,
    )
    _tell_requester(
        ticket,
        f"Request {ticket.ticketNumber} was declined",
        f'"{ticket.title or ticket.category}" was declined. Reason: {reason}',
    )


FORWARDED_SUMMARY = "Sent to the procurement system. The requester was emailed the link."


def _forward_to_procurement(user, ticket, now, note):
    """The request needs something bought: hand it to the procurement system.

    The requester is emailed the procurement link, and the request is resolved
    and closed at once. Nothing is left to confirm here, because the next step
    is in the other system.
    """
    release(ticket)
    summary = f"{FORWARDED_SUMMARY} {note}".strip()
    conflict = apply_status_transition(
        user, KIND_SERVICE, ticket, ticket.status, "RESOLVED", summary
    )
    if conflict is not None:
        raise LifecycleRefused(conflict.data["detail"])
    close_ticket(KIND_SERVICE, ticket.pk, actor=user, forwarded=True, now=now)
    _tell_requester(
        ticket,
        f"Request {ticket.ticketNumber} was sent to procurement",
        f'"{ticket.title or ticket.category}" needs a purchase. Please submit it in the '
        "procurement system. The link is in your email.",
    )


def _provide(user, ticket, now):
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        provided_at=now, provided_by=user, updatedAt=now
    )
    ticket.refresh_from_db()
    issue(ticket, user, now)
    entry = record_audit(
        KIND_SERVICE,
        ticket,
        user,
        TicketAuditEntry.ACTION_REQUEST_PROVIDED,
        created_at=now,
    )
    # Something lent out gets its own email: what was handed over, and when
    # to bring it back. Nothing else needs one at this step.
    if current_allocation(ticket) is not None:
        from ismp.requester_email import notify_requester_status_change

        notify_requester_status_change(KIND_SERVICE, ticket, entry)
    _tell_requester(
        ticket,
        f"Request {ticket.ticketNumber} was provided",
        f'"{ticket.title or ticket.category}" has been provided.',
    )
    # Handing the work over is one of the two moments the completion
    # certificate is made. Completing later finds it and changes nothing.
    from ismp.certificates import TRIGGER_PROVIDED, ensure_certificate

    ensure_certificate(ticket, user, created_at=now, trigger=TRIGGER_PROVIDED)


def _complete(user, ticket, summary, condition="", now=None):
    now = now or timezone.now()
    borrowed = current_allocation(ticket) is not None
    if borrowed:
        held = ticket.allocations.select_related("resource").order_by("-id").first()
        # A booked room or vehicle is used, not handed back, so no condition is asked.
        is_room = held is not None and returns_nothing(held.resource)
        if not condition and not is_room:
            raise LifecycleRefused(
                "Say what condition it came back in.",
                code=status.HTTP_400_BAD_REQUEST,
                field="condition",
            )
        give_back(ticket, user, now, condition or "good", summary)
    # The normal Resolve action is the other moment the certificate is made.
    from ismp.certificates import TRIGGER_RESOLVED

    conflict = apply_status_transition(
        user,
        KIND_SERVICE,
        ticket,
        ticket.status,
        "RESOLVED",
        summary,
        certificate_trigger=TRIGGER_RESOLVED,
    )
    if conflict is not None:
        raise LifecycleRefused(conflict.data["detail"])
    if borrowed:
        # The officer has the item back in hand, so there is nothing left for
        # the requester to confirm. Anything else waits for their answer.
        close_ticket(KIND_SERVICE, ticket.pk, actor=user, at_return=True, now=now)


class RequestLifecycleView(APIView):
    permission_classes = [ISMPBearerRequired, CanActOnRequests]

    @extend_schema(
        tags=["Tickets"],
        summary="Approve, decline, provide or complete a service request",
        request=RequestLifecycleSerializer,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(
                description="Unknown action, or the reason or summary is missing."
            ),
            404: OpenApiResponse(description="No such request in the queue."),
            409: OpenApiResponse(
                description=(
                    "The request is in the wrong stage for that action, is "
                    "closed, or has not been picked up or accepted."
                )
            ),
        },
    )
    def post(self, request, ticket_number):
        _, scope = get_queue_scope(request.user)
        found = find_ticket(ticket_number.strip(), scope)
        if found is None:
            return Response(
                {"detail": "Ticket not found."}, status=status.HTTP_404_NOT_FOUND
            )
        kind, ticket = found
        if kind != KIND_SERVICE:
            return Response(
                {"detail": "Only service requests have delivery steps."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = RequestLifecycleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        action = serializer.validated_data["action"]
        reason = serializer.validated_data["reason"]
        summary = serializer.validated_data["summary"]
        now = timezone.now()

        try:
            with transaction.atomic():
                # Lock the row so two officers cannot act on one request at once.
                ticket = ServiceRequest.objects.select_for_update().get(pk=ticket.pk)
                _check_can_act(ticket, action)
                if action == ACTION_APPROVE:
                    _approve(request.user, ticket, now, serializer.validated_data)
                elif action == ACTION_DECLINE:
                    _decline(request.user, ticket, now, reason)
                elif action == ACTION_PROVIDE:
                    _provide(request.user, ticket, now)
                elif action == ACTION_FORWARD:
                    _forward_to_procurement(request.user, ticket, now, reason)
                else:
                    _complete(
                        request.user,
                        ticket,
                        summary,
                        serializer.validated_data.get("condition", ""),
                        now,
                    )
        except LifecycleRefused as refusal:
            return refusal.response

        ticket = (
            ServiceRequest.objects.select_related(
                "service", "department", "campus", "requester", "assigned_to__profile"
            )
            .prefetch_related("allocations__resource")
            .get(pk=ticket.pk)
        )
        return Response(_serialize_service(ticket, timezone.now(), request.user.pk))


def _resource_options(user, ticket, stock=None):
    """What can be reserved for a request, and how much of it is free."""
    stock = list(_stock_for(ticket).select_related("campus")) if stock is None else stock
    start, end = requested_window(ticket)
    reserve_from = start or timezone.now()
    wants = needs_stock(ticket, stock)
    # A venue booking offers the venues; a borrowed item offers the stock.
    if not is_borrowed(ticket) and wants:
        stock = [item for item in stock if item.is_bookable]
    suggested = suggest_resource(ticket, stock)
    return {
        "borrowed": is_borrowed(ticket),
        "booking": wants and not is_borrowed(ticket),
        "needs_resource": wants and bool(stock),
        "quantity": requested_quantity(ticket),
        "starts_at": start,
        "ends_at": end,
        "suggested_id": suggested.pk if suggested else None,
        "can_override": _role_of(user) in OVERRIDE_ROLES,
        "resources": [
            {
                "id": resource.pk,
                "code": resource.code,
                "name": resource.name,
                "total": resource.total_quantity,
                "under_repair": resource.under_repair_quantity,
                "free": free_units(resource, reserve_from, end),
                "is_bookable": resource.is_bookable,
                "clashes": clash_summary(clashing_allocations(resource, reserve_from, end))
                if resource.is_bookable
                else [],
                # Other requests still waiting for this item at these times, so the
                # officer can see the demand before choosing who gets it. Only a
                # booking has them: stock lent by the piece does not.
                **(
                    {
                        "waiting": [
                            {
                                "ticket_number": other.ticketNumber,
                                "title": other.title,
                                "starts_at": requested_window(other)[0],
                                "ends_at": requested_window(other)[1],
                            }
                            for other in (
                                waiting_requests(
                                    resource,
                                    ticket.department,
                                    ticket.campus,
                                    start,
                                    end,
                                    exclude_pk=ticket.pk,
                                )
                                if start and end
                                else []
                            )
                        ]
                    }
                    if resource.is_bookable
                    else {}
                ),
            }
            for resource in stock
        ],
    }


def _service_ticket_or_response(request, ticket_number):
    """The service request in the officer's queue, or the error to send back."""
    _, scope = get_queue_scope(request.user)
    found = find_ticket(ticket_number.strip(), scope)
    if found is None:
        return None, Response({"detail": "Ticket not found."}, status=status.HTTP_404_NOT_FOUND)
    kind, ticket = found
    if kind != KIND_SERVICE:
        return None, Response(
            {"detail": "Only service requests have delivery steps."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return ticket, None


class RequestResourceOptionsView(APIView):
    """What an approver can reserve a borrowed item from, and what is free.

    The stock on the request's campus and department, how many of each are
    free for the dates asked for, and which one the request probably means.
    """

    permission_classes = [ISMPBearerRequired, CanActOnRequests]

    @extend_schema(
        tags=["Resources"],
        summary="The stock a service request can be reserved from",
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request, ticket_number):
        ticket, refusal = _service_ticket_or_response(request, ticket_number)
        if refusal is not None:
            return refusal
        return Response(_resource_options(request.user, ticket))


class RequestReviewView(APIView):
    """Everything the officer's Review, Confirm and Approve screens show.

    ``kind`` says what there is to compare: ``stock`` (quantity asked against
    quantity free), ``booking`` (the calendar of the item or venue) or
    ``task`` (the officer's own calendar and workload). ``provider`` is who the
    requester will be told to contact. Nothing is changed by reading this.
    """

    permission_classes = [ISMPBearerRequired, CanActOnRequests]

    @extend_schema(
        tags=["Tickets"],
        summary="What to review before approving a service request",
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request, ticket_number):
        ticket, refusal = _service_ticket_or_response(request, ticket_number)
        if refusal is not None:
            return refusal

        stock = list(_stock_for(ticket).select_related("campus"))
        kind = effective_kind(ticket, stock)
        return Response(
            {
                "kind": kind,
                "asked": asked_summary(ticket),
                "options": _resource_options(request.user, ticket, stock) if kind != "task" else None,
                "provider": provider_details(ticket, request.user),
                "schedule": officer_schedule(ticket),
                "procurement_url": getattr(settings, "ISMP_PROCUREMENT_URL", ""),
            }
        )
