"""Requester confirmation and reopening actions for resolved tickets."""

from collections.abc import Mapping

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.accounts import create_reopen_notification
from ismp.audit import record_audit, record_status_change
from ismp.auto_assignment import pool_profiles
from ismp.models import (
    Incident,
    ServiceRequest,
    UserProfile,
)
from ismp.reopen_routing import (
    next_tier_recipients,
    record_reopen_escalation,
    reopen_recipients,
    resolver_tier,
)
from ismp.sla_clock import transition_clock
from ismp.sla_service import transition_service_clock
from ismp.throttles import TrackVerifyThrottle
from ismp.ticket_closure import already_closed_payload, close_ticket
from ismp.ticket_closure_info import (
    ACTION_REQUESTER_REOPENED,
    CLOSED,
    RESOLVED,
    requester_reopen_count,
)
from ismp.ticket_events import announce_reopened
from ismp.ticket_feedback import (
    REOPEN_BLOCKED_FROM_RATING,
    saved_rating,
    ticket_number_from_token,
)
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE, UPDATED_FIELD
from ismp.tracking import (
    TRACK_FAILED,
    verify_incident_proof,
)

MAX_REOPEN_REASON_LENGTH = 1000

REOPENED = "REOPENED"
MAX_REQUESTER_REOPENS = 2
REOPEN_LIMIT_MESSAGE = (
    "This ticket has been reopened twice. Please report a new issue, "
    "or contact the service team."
)

class RequesterActionSerializer(serializers.Serializer):
    proof = serializers.CharField(
        required=False,
        max_length=254,
        trim_whitespace=True,
        allow_blank=True,
    )

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown_fields = set(data) - set(self.fields)
            if unknown_fields:
                raise serializers.ValidationError(
                    {"non_field_errors": ["Unexpected fields are not accepted."]}
                )
        return super().to_internal_value(data)


class RequesterTicketReopenSerializer(RequesterActionSerializer):
    reason = serializers.CharField(
        required=True,
        max_length=MAX_REOPEN_REASON_LENGTH,
        trim_whitespace=True,
        allow_blank=False,
        error_messages={
            "blank": "A reopening reason is required.",
            "required": "A reopening reason is required.",
        },
    )


def _find_locked_ticket(ticket_number):
    number = ticket_number.strip()
    prefix = number.upper()
    if prefix.startswith("INC-"):
        candidates = [
            (
                KIND_INCIDENT,
                Incident.objects.filter(ticket_number=number),
            )
        ]
    elif prefix.startswith("REQ-"):
        candidates = [
            (
                KIND_SERVICE,
                ServiceRequest.objects.filter(
                    ticketNumber=number,
                    ticket_type="SERVICE",
                ),
            )
        ]
    else:
        candidates = [
            (KIND_INCIDENT, Incident.objects.filter(ticket_number=number)),
            (
                KIND_SERVICE,
                ServiceRequest.objects.filter(
                    ticketNumber=number,
                    ticket_type="SERVICE",
                ),
            ),
        ]

    for kind, queryset in candidates:
        ticket = (
            queryset.filter(deleted_at__isnull=True)
            .select_related("requester", "assigned_to", "campus", "department")
            .select_for_update(of=("self",))
            .first()
        )
        if ticket is not None:
            return kind, ticket
    return None


def _authorize_requester(request, kind, ticket, proof):
    if request.user.is_authenticated:
        if ticket.requester_id != request.user.pk:
            return None, Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return request.user, None

    if (
        kind != KIND_INCIDENT
        or ticket.requester_id is not None
    ):
        return None, Response(TRACK_FAILED, status=status.HTTP_403_FORBIDDEN)

    proof_status, proof_response = verify_incident_proof(ticket, proof or "")
    if proof_status is not None:
        return None, Response(proof_response, status=proof_status)
    return None, None


def _ticket_number(kind, ticket):
    return ticket.ticket_number if kind == KIND_INCIDENT else ticket.ticketNumber


def _reopening_recipients(ticket, actor):
    if ticket.assigned_to_id is not None:
        if ticket.assigned_to_id == getattr(actor, "pk", None):
            return []
        if UserProfile.objects.filter(
            user_id=ticket.assigned_to_id,
            notify_ticket_updates=False,
        ).exists():
            return []
        return [ticket.assigned_to]

    excluded_ids = {ticket.requester_id, getattr(actor, "pk", None)}
    return [
        profile.user
        for profile in pool_profiles(ticket)
        if profile.user_id not in excluded_ids
        and profile.notify_ticket_updates
    ]


def _notify_reopening(kind, ticket, actor, reason, recipients=None):
    number = _ticket_number(kind, ticket)
    title = ticket.title if kind == KIND_INCIDENT else ticket.title or ticket.category
    if recipients is None:
        recipients = _reopening_recipients(ticket, actor)
    for recipient in recipients:
        create_reopen_notification(recipient, number, title, reason)
    announce_reopened(kind, ticket, actor, recipients, reason)
    
class RequesterTicketActionView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [TrackVerifyThrottle]
    serializer_class = RequesterActionSerializer

    @extend_schema(
        tags=["Tickets"],
        request=RequesterActionSerializer,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(description="Invalid action details."),
            403: OpenApiResponse(description="Requester verification failed."),
            404: OpenApiResponse(description="Ticket not found."),
            409: OpenApiResponse(
                description=(
                    "The ticket is not awaiting requester confirmation. "
                    "Confirming a closed ticket answers with code "
                    "ticket_already_closed."
                )
            ),
        },
    )
    def post(self, request, ticket_number):
        return self.handle(request, ticket_number)

    def authorize(self, request, kind, ticket, proof):
        return _authorize_requester(request, kind, ticket, proof)

    def ticket_not_found(self, request):
        if request.user.is_authenticated:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(
            TRACK_FAILED,
            status=status.HTTP_403_FORBIDDEN,
        )

    def refuse_not_awaiting(self, kind, ticket):
        """409 for a ticket this action cannot run on."""
        return Response(
            {"detail": "The ticket is not awaiting confirmation."},
            status=status.HTTP_409_CONFLICT,
        )

    def handle(self, request, ticket_number):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        proof = serializer.validated_data.get("proof", "")
        with transaction.atomic():
            found = _find_locked_ticket(ticket_number)
            if found is None:
                return self.ticket_not_found(request)
            kind, ticket = found
            actor, error = self.authorize(request, kind, ticket, proof)
            if error is not None:
                return error

            if ticket.status != RESOLVED or ticket.resolved_at is None:
                return self.refuse_not_awaiting(kind, ticket)
            return self.perform_action(
                request,
                kind,
                ticket,
                actor,
                serializer.validated_data,
            )

    def perform_action(self, request, kind, ticket, actor, data):
        reason = data["reason"]
        number = _ticket_number(kind, ticket)
        rating = saved_rating(number)
        if rating is not None and rating >= REOPEN_BLOCKED_FROM_RATING:
            return Response(
                {
                    "detail": (
                        f"This ticket was rated {rating} out of 5, "
                        "so it can only be closed."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        audit_kind = "incident" if kind == KIND_INCIDENT else "service"
        if requester_reopen_count(audit_kind, ticket) >= MAX_REQUESTER_REOPENS:
            return Response(
                {"detail": REOPEN_LIMIT_MESSAGE},
                status=status.HTTP_409_CONFLICT,
            )

        previous_holder = ticket.assigned_to
        resolved_at_tier = resolver_tier(ticket)

        now = timezone.now()
        clock_updates = (
            transition_clock(ticket, RESOLVED, REOPENED, now)
            if kind == KIND_INCIDENT
            else transition_service_clock(ticket, RESOLVED, REOPENED, now)
        )
        updates = {
            "status": REOPENED,
            UPDATED_FIELD[kind]: now,
            "assigned_to": None,
            "accepted_at": None,
            "auto_assigned": False,
            **clock_updates,
        }
        if kind == KIND_INCIDENT:
            updates.update(
                unpicked_since=now,
                unpicked_episode=F("unpicked_episode") + 1,
                sla_breach_at=None,
                sla_escalation_episode=F("sla_escalation_episode") + 1,
            )

        updated = type(ticket).objects.filter(
            pk=ticket.pk,
            status=RESOLVED,
            deleted_at__isnull=True,
        ).update(**updates)
        if not updated:
            return Response(
                {"detail": "The ticket is no longer awaiting confirmation."},
                status=status.HTTP_409_CONFLICT,
            )
        ticket.refresh_from_db()

        record_status_change(audit_kind, ticket, actor, RESOLVED, REOPENED, now)
        record_audit(
            audit_kind,
            ticket,
            actor,
            ACTION_REQUESTER_REOPENED,
            field="status",
            old_value=RESOLVED,
            new_value=REOPENED,
            reason=reason,
            created_at=now,
        )

        tier, tier_users = next_tier_recipients(ticket, resolved_at_tier)
        if kind == KIND_INCIDENT:
            record_reopen_escalation(ticket, tier, actor, reason, previous_holder)
        recipients = reopen_recipients(ticket, tier_users, previous_holder)
        _notify_reopening(kind, ticket, actor, reason, recipients)
        return Response(
            {
                "ticket_number": _ticket_number(kind, ticket),
                "status": ticket.status,
                "resolution_summary": ticket.resolution_summary,
                "resolved_at": ticket.resolved_at,
            }
        )


class RequesterTicketConfirmView(RequesterTicketActionView):
    def refuse_not_awaiting(self, kind, ticket):
        """Refuse a confirmation of a ticket that is already closed.

        Both confirm paths, signed in and email link, come through here, so
        the answer is written once.
        """
        if ticket.status == CLOSED:
            return Response(
                already_closed_payload(kind, ticket),
                status=status.HTTP_409_CONFLICT,
            )
        return super().refuse_not_awaiting(kind, ticket)

    @extend_schema(
        operation_id="confirm_resolved_ticket",
        summary="Confirm that a ticket has been resolved",
        tags=["Tickets"],
        request=RequesterActionSerializer,
    )
    def post(self, request, ticket_number):
        return super().post(request, ticket_number)

    def perform_action(self, request, kind, ticket, actor, data):
        closed = close_ticket(
            kind,
            ticket.pk,
            actor=actor,
            requester_confirmed=True,
        )
        if closed is None:
            ticket.refresh_from_db(fields=["status"])
            return self.refuse_not_awaiting(kind, ticket)
        return Response(
            {
                "ticket_number": _ticket_number(kind, closed),
                "status": closed.status,
                "closed_at": closed.closed_at,
            }
        )


class RequesterTicketReopenView(RequesterTicketActionView):
    serializer_class = RequesterTicketReopenSerializer

    @extend_schema(
        operation_id="reopen_resolved_ticket",
        summary="Reopen a resolved ticket",
        tags=["Tickets"],
        request=RequesterTicketReopenSerializer,
    )
    def post(self, request, ticket_number):
        return super().post(request, ticket_number)

    def perform_action(self, request, kind, ticket, actor, data):
        reason = data["reason"]
        number = _ticket_number(kind, ticket)
        rating = saved_rating(number)
        if rating is not None and rating >= REOPEN_BLOCKED_FROM_RATING:
            return Response(
                {
                    "detail": (
                        f"This ticket was rated {rating} out of 5, "
                        "so it can only be closed."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )
        now = timezone.now()
        clock_updates = (
            transition_clock(ticket, RESOLVED, "IN_PROGRESS", now)
            if kind == KIND_INCIDENT
            else transition_service_clock(
                ticket, RESOLVED, "IN_PROGRESS", now
            )
        )
        updates = {
            "status": "IN_PROGRESS",
            UPDATED_FIELD[kind]: now,
            **clock_updates,
        }
        if kind == KIND_INCIDENT:
            updates.update(
                unpicked_since=(
                    now
                    if ticket.assigned_to_id is None
                    or ticket.accepted_at is None
                    else None
                ),
                unpicked_episode=F("unpicked_episode") + 1,
                sla_breach_at=None,
                sla_escalation_episode=F("sla_escalation_episode") + 1,
            )

        updated = type(ticket).objects.filter(
            pk=ticket.pk,
            status=RESOLVED,
            deleted_at__isnull=True,
        ).update(**updates)
        if not updated:
            return Response(
                {"detail": "The ticket is no longer awaiting confirmation."},
                status=status.HTTP_409_CONFLICT,
            )
        ticket.refresh_from_db()

        record_status_change(
            "incident" if kind == KIND_INCIDENT else "service",
            ticket,
            actor,
            RESOLVED,
            "IN_PROGRESS",
            now,
        )
        record_audit(
            "incident" if kind == KIND_INCIDENT else "service",
            ticket,
            actor,
            ACTION_REQUESTER_REOPENED,
            field="status",
            old_value=RESOLVED,
            new_value="IN_PROGRESS",
            reason=reason,
            created_at=now,
        )
        _notify_reopening(kind, ticket, actor, reason)
        return Response(
            {
                "ticket_number": _ticket_number(kind, ticket),
                "status": ticket.status,
                "resolution_summary": ticket.resolution_summary,
                "resolved_at": ticket.resolved_at,
            }
        )


class FeedbackLinkActionView(RequesterTicketActionView):
    """Close or reopen from the link in the resolved email.

    The token is signed, names one ticket and expires, so holding the link is
    the proof: no sign-in and no ticket proof are asked for. This is what lets
    a public reporter with no account confirm or reopen their ticket.
    """

    LINK_NOT_FOUND = {"detail": "This feedback link is not valid or has expired."}

    def post(self, request, token):
        number = ticket_number_from_token(token)
        if number is None:
            return Response(
                self.LINK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND
            )
        return self.handle(request, number)

    def authorize(self, request, kind, ticket, proof):
        # Somebody holding the emailed link may act even without an account.
        actor = request.user if request.user.is_authenticated else None
        if actor is not None and ticket.requester_id != actor.pk:
            # Do not credit the action to a signed-in bystander.
            actor = None
        return actor, None

    def ticket_not_found(self, request):
        return Response(self.LINK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)


class FeedbackLinkConfirmView(FeedbackLinkActionView, RequesterTicketConfirmView):
    @extend_schema(
        operation_id="confirm_resolved_ticket_by_link",
        summary="Confirm that a ticket has been resolved, from the email link",
        tags=["Tickets"],
        request=RequesterActionSerializer,
    )
    def post(self, request, token):
        return FeedbackLinkActionView.post(self, request, token)


class FeedbackLinkReopenView(FeedbackLinkActionView, RequesterTicketReopenView):
    @extend_schema(
        operation_id="reopen_resolved_ticket_by_link",
        summary="Reopen a resolved ticket, from the email link",
        tags=["Tickets"],
        request=RequesterTicketReopenSerializer,
    )
    def post(self, request, token):
        return FeedbackLinkActionView.post(self, request, token)
