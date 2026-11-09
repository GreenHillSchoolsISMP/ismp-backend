"""Ticket participant update timelines and public replies."""

from collections.abc import Mapping

from django.db import transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.audit import record_audit
from ismp.campus_queue import ROLE_OFFICER
from ismp.ticket_closure_info import ACTION_REQUESTER_REOPENED
from ismp.oidc_auth import ISMPBearerRequired
from ismp.models import (
    Incident,
    Notification,
    ServiceRequest,
    TicketAuditEntry,
    TicketPublicMessage,
    UserProfile,
)
from ismp.ticket_progress_tracker import STATUS_STAGE, get_tracker_progress


STATUS_LABELS = {
    kind: dict(model.STATUS_CHOICES)
    for kind, model in (
        ("incident", Incident),
        ("service_request", ServiceRequest),
    )
}
HOLD_STATUSES = {
    kind: {
        status_value
        for status_value, stage in STATUS_STAGE[kind].items()
        if stage == "On Hold"
    }
    for kind in STATUS_STAGE
}
MAX_PUBLIC_MESSAGE_LENGTH = 1000


class TicketTimelineEntrySerializer(serializers.Serializer):
    at = serializers.DateTimeField()
    label = serializers.CharField()
    note = serializers.CharField()
    type = serializers.ChoiceField(
        choices=("status_change", "public_message")
    )
    sender = serializers.ChoiceField(
        choices=("requester", "technician"),
        allow_null=True,
        required=False,
    )
    sender_name = serializers.CharField(allow_null=True, required=False)


class TicketUpdatesResponseSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=("incident", "service_request"))
    ticket_number = serializers.CharField()
    status_history_complete = serializers.BooleanField()
    timeline = TicketTimelineEntrySerializer(many=True)


class PublicMessageCreateSerializer(serializers.Serializer):
    message = serializers.CharField(
        max_length=MAX_PUBLIC_MESSAGE_LENGTH,
        trim_whitespace=True,
        error_messages={
            "blank": "Enter a message.",
            "required": "Enter a message.",
        },
    )

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown_fields = set(data) - {"message"}
            if unknown_fields:
                raise serializers.ValidationError(
                    {
                        "non_field_errors": [
                            "Only the message field is accepted."
                        ]
                    }
                )
        return super().to_internal_value(data)


def _find_participant_ticket(user, ticket_number, lock=False):
    number = ticket_number.strip()
    prefix = number.upper()

    if prefix.startswith("INC-"):
        candidates = [
            (
                "incident",
                Incident.objects.filter(ticket_number=number),
            )
        ]
    elif prefix.startswith("REQ-"):
        candidates = [
            (
                "service_request",
                ServiceRequest.objects.filter(
                    ticketNumber=number,
                    ticket_type="SERVICE",
                ),
            )
        ]
    else:
        candidates = [
            ("incident", Incident.objects.filter(ticket_number=number)),
            (
                "service_request",
                ServiceRequest.objects.filter(
                    ticketNumber=number,
                    ticket_type="SERVICE",
                ),
            ),
        ]

    for kind, queryset in candidates:
        queryset = queryset.filter(deleted_at__isnull=True).select_related(
            "requester__profile",
            "assigned_to__profile",
        )
        if lock:
            queryset = queryset.select_for_update(of=("self",))
        ticket = queryset.first()
        if ticket is None:
            continue

        if ticket.requester_id == user.pk:
            return kind, ticket

        if (
            ticket.assigned_to_id == user.pk
            and UserProfile.objects.filter(
                user_id=user.pk,
                role=ROLE_OFFICER,
            ).exists()
        ):
            return kind, ticket

    return None


def _ticket_number(kind, ticket):
    return (
        ticket.ticket_number
        if kind == "incident"
        else ticket.ticketNumber
    )


def _display_name(user):
    if user is None:
        return None
    profile = getattr(user, "profile", None)
    full_name = profile.full_name.strip() if profile is not None else ""
    if full_name:
        return full_name
    full_name = user.get_full_name().strip()
    return full_name or None


def _message_sender_fields(message, ticket):
    if message.author_id is None:
        sender = None
    elif message.author_id == ticket.requester_id:
        sender = "requester"
    else:
        sender = "technician"
    return {
        "sender": sender,
        "sender_name": _display_name(message.author),
    }


def _notify_participant(sender, recipient, ticket_number):
    if recipient is None or recipient.pk == sender.pk:
        return
    if UserProfile.objects.filter(user_id=recipient.pk).values_list(
        "notify_ticket_updates", flat=True
    ).first() is False:
        return
    Notification.objects.create(
        user=recipient,
        kind="ticket",
        title=f"New message on ticket {ticket_number}",
        message="Open the ticket to view the new message.",
        ticket_number=ticket_number,
    )


def _status_note(kind, entry):
    tracker_kind = "service" if kind == "service_request" else kind
    labels = STATUS_LABELS[kind]
    old_label = labels.get(entry.old_value, entry.old_value or "unknown status")
    new_label = labels.get(entry.new_value, entry.new_value or "unknown status")
    note = f"Status changed from {old_label} to {new_label}."
    if (
        entry.new_value in HOLD_STATUSES[tracker_kind]
        and entry.reason.strip()
    ):
        note += f" Reason: {entry.reason.strip()}"
    return note


def _timeline(kind, ticket):
    owner_filter = (
        {"incident": ticket}
        if kind == "incident"
        else {"service_request": ticket}
    )
    audit_entries = TicketAuditEntry.objects.filter(
        **owner_filter,
        action=TicketAuditEntry.ACTION_STATUS_CHANGED,
        field="status",
    ).order_by("created_at", "pk")
    reopen_entries = TicketAuditEntry.objects.filter(
        **owner_filter,
        action=ACTION_REQUESTER_REOPENED,
        field="status",
    ).order_by("created_at", "pk")
    public_messages = TicketPublicMessage.objects.filter(
        **owner_filter
    ).select_related("author__profile").order_by("created_at", "pk")

    events = [
        (
            entry.created_at,
            "status_change",
            entry.pk,
            {
                "at": entry.created_at,
                "label": "Status changed",
                "note": _status_note(kind, entry),
                "type": "status_change",
            },
        )
        for entry in audit_entries
    ]
    events.extend(
        (
            entry.created_at,
            "status_change",
            entry.pk,
            {
                "at": entry.created_at,
                "label": "Ticket reopened",
                "note": (
                    "The requester reopened this ticket."
                    + (
                        f" Reason: {entry.reason.strip()}"
                        if entry.reason.strip()
                        else ""
                    )
                ),
                "type": "status_change",
            },
        )
        for entry in reopen_entries
    )
    events.extend(
        (
            message.created_at,
            "public_message",
            message.pk,
            {
                "at": message.created_at,
                "label": "Public message",
                "note": message.body,
                "type": "public_message",
                **_message_sender_fields(message, ticket),
            },
        )
        for message in public_messages
    )
    events.sort(key=lambda event: event[:3], reverse=True)
    return [event[3] for event in events]


def _updates_payload(kind, ticket):
    tracker_kind = "incident" if kind == "incident" else "service"
    return {
        "kind": kind,
        "ticket_number": _ticket_number(kind, ticket),
        "status_history_complete": get_tracker_progress(
            tracker_kind, ticket
        )["history_complete"],
        "timeline": _timeline(kind, ticket),
    }


class TicketUpdatesView(APIView):
    permission_classes = [ISMPBearerRequired, IsAuthenticated]

    @extend_schema(
        tags=["Tickets"],
        operation_id="get_owned_ticket_updates",
        summary="List updates for a ticket participant",
        description=(
            "Returns recorded status changes and explicitly public messages "
            "for the requester or the currently assigned Campus Action "
            "Officer, newest first. Other staff do not gain access through "
            "their queue role. Internal work notes are not included. Older "
            "status history may be incomplete; no missing events are inferred."
        ),
        responses={
            200: TicketUpdatesResponseSerializer,
            401: OpenApiResponse(description="Authentication is required."),
            404: OpenApiResponse(
                description="Ticket not found or not accessible to the user.",
                response=OpenApiTypes.OBJECT,
            ),
        },
    )
    def get(self, request, ticket_number):
        found = _find_participant_ticket(request.user, ticket_number)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        kind, ticket = found
        return Response(_updates_payload(kind, ticket))

    @extend_schema(
        tags=["Tickets"],
        operation_id="create_owned_ticket_public_message",
        summary="Add a public message as a ticket participant",
        request=PublicMessageCreateSerializer,
        responses={
            201: TicketTimelineEntrySerializer,
            400: OpenApiResponse(description="The message is blank or too long."),
            401: OpenApiResponse(description="Authentication is required."),
            404: OpenApiResponse(
                description="Ticket not found or not accessible to the user.",
                response=OpenApiTypes.OBJECT,
            ),
        },
    )
    def post(self, request, ticket_number):
        with transaction.atomic():
            found = _find_participant_ticket(
                request.user,
                ticket_number,
                lock=True,
            )
            if found is None:
                return Response(
                    {"detail": "Ticket not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            kind, ticket = found

            serializer = PublicMessageCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            owner = (
                {"incident": ticket}
                if kind == "incident"
                else {"service_request": ticket}
            )
            message = TicketPublicMessage.objects.create(
                author=request.user,
                body=serializer.validated_data["message"],
                **owner,
            )
            audit_kind = "service" if kind == "service_request" else kind
            record_audit(
                audit_kind,
                ticket,
                request.user,
                TicketAuditEntry.ACTION_PUBLIC_MESSAGE_SENT,
                field="public_message_id",
                new_value=str(message.pk),
            )
            recipient = (
                ticket.assigned_to
                if ticket.requester_id == request.user.pk
                else ticket.requester
            )
            _notify_participant(
                request.user,
                recipient,
                _ticket_number(kind, ticket),
            )
            event = {
                "at": message.created_at,
                "label": "Public message",
                "note": message.body,
                "type": "public_message",
                **_message_sender_fields(message, ticket),
            }
        return Response(event, status=status.HTTP_201_CREATED)
