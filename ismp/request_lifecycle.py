"""The delivery steps of a service request (officer actions).

POST technician/tickets/<ticket_number>/lifecycle/ takes one of four actions:

* ``approve``  - the request will be provided. Starts the work.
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

from django.db import transaction
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.audit import record_audit, record_status_change
from ismp.campus_queue import _serialize_service, get_queue_scope
from ismp.models import Notification, ServiceRequest, TicketAuditEntry, UserProfile
from ismp.oidc_auth import ISMPBearerRequired
from ismp.request_stage import (
    APPROVED,
    COMPLETED,
    DECLINED,
    PENDING,
    PROVIDED,
    lifecycle_stage,
)
from ismp.sla_service import transition_service_clock
from ismp.ticket_status import (
    KIND_SERVICE,
    LOCKED_STATUSES,
    MAX_SUMMARY_LENGTH,
    NOT_STARTED_STATUSES,
    PICK_FIRST_MESSAGE,
    CanUpdateTicketStatus,
    apply_status_transition,
    find_ticket,
)

ACTION_APPROVE = "approve"
ACTION_DECLINE = "decline"
ACTION_PROVIDE = "provide"
ACTION_COMPLETE = "complete"
ACTIONS = (ACTION_APPROVE, ACTION_DECLINE, ACTION_PROVIDE, ACTION_COMPLETE)

MAX_REASON_LENGTH = 1000

# The stages a request must be in for each action.
ALLOWED_STAGES = {
    ACTION_APPROVE: {PENDING},
    ACTION_DECLINE: {PENDING, APPROVED},
    ACTION_PROVIDE: {APPROVED},
    ACTION_COMPLETE: {APPROVED, PROVIDED},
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

    def __init__(self, detail, code=status.HTTP_409_CONFLICT, field=None):
        super().__init__(detail)
        self.response = Response(
            {field: [detail]} if field else {"detail": detail}, status=code
        )


class RequestLifecycleSerializer(serializers.Serializer):
    action = serializers.ChoiceField(
        choices=ACTIONS,
        error_messages={
            "invalid_choice": "Action must be one of: approve, decline, provide, complete."
        },
    )
    reason = serializers.CharField(
        required=False, allow_blank=True, max_length=MAX_REASON_LENGTH
    )
    summary = serializers.CharField(
        required=False, allow_blank=True, max_length=MAX_SUMMARY_LENGTH
    )

    def validate(self, attrs):
        action = attrs["action"]
        reason = (attrs.get("reason") or "").strip()
        summary = (attrs.get("summary") or "").strip()
        if action == ACTION_DECLINE and not reason:
            raise serializers.ValidationError(
                {"reason": ["Say why this request is declined."]}
            )
        if action == ACTION_COMPLETE and not summary:
            raise serializers.ValidationError(
                {"summary": ["Enter a summary before completing this request."]}
            )
        attrs["reason"] = reason
        attrs["summary"] = summary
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


def _approve(user, ticket, now):
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        approved_at=now, approved_by=user, updatedAt=now
    )
    ticket.refresh_from_db()
    if ticket.status in NOT_STARTED_STATUSES:
        conflict = apply_status_transition(
            user, KIND_SERVICE, ticket, ticket.status, "IN_PROGRESS"
        )
        if conflict is not None:
            raise LifecycleRefused(conflict.data["detail"])
    record_audit(
        KIND_SERVICE,
        ticket,
        user,
        TicketAuditEntry.ACTION_REQUEST_APPROVED,
        created_at=now,
    )
    _tell_requester(
        ticket,
        f"Request {ticket.ticketNumber} was approved",
        f'"{ticket.title or ticket.category}" was approved and will be provided.',
    )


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


def _provide(user, ticket, now):
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        provided_at=now, provided_by=user, updatedAt=now
    )
    ticket.refresh_from_db()
    record_audit(
        KIND_SERVICE,
        ticket,
        user,
        TicketAuditEntry.ACTION_REQUEST_PROVIDED,
        created_at=now,
    )
    _tell_requester(
        ticket,
        f"Request {ticket.ticketNumber} was provided",
        f'"{ticket.title or ticket.category}" has been provided.',
    )


def _complete(user, ticket, summary):
    conflict = apply_status_transition(
        user, KIND_SERVICE, ticket, ticket.status, "RESOLVED", summary
    )
    if conflict is not None:
        raise LifecycleRefused(conflict.data["detail"])


class RequestLifecycleView(APIView):
    permission_classes = [ISMPBearerRequired, CanUpdateTicketStatus]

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
                    _approve(request.user, ticket, now)
                elif action == ACTION_DECLINE:
                    _decline(request.user, ticket, now, reason)
                elif action == ACTION_PROVIDE:
                    _provide(request.user, ticket, now)
                else:
                    _complete(request.user, ticket, summary)
        except LifecycleRefused as refusal:
            return refusal.response

        ticket = ServiceRequest.objects.select_related(
            "service", "department", "campus", "requester", "assigned_to__profile"
        ).get(pk=ticket.pk)
        return Response(_serialize_service(ticket, timezone.now(), request.user.pk))
