"""Requester-owned ticket update timelines and public replies."""

from collections.abc import Mapping

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.oidc_auth import ISMPBearerRequired
from ismp.models import (
    Incident,
    ServiceRequest,
    TicketAuditEntry,
    TicketPublicMessage,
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


def _find_owned_ticket(user, ticket_number):
    number = ticket_number.strip()
    prefix = number.upper()

    if prefix.startswith("INC-"):
        incident = Incident.objects.filter(
            ticket_number=number,
            requester=user,
            deleted_at__isnull=True,
        ).first()
        return ("incident", incident) if incident is not None else None

    if prefix.startswith("REQ-"):
        ticket = ServiceRequest.objects.filter(
            ticketNumber=number,
            requester=user,
            ticket_type="SERVICE",
            deleted_at__isnull=True,
        ).first()
        return ("service_request", ticket) if ticket is not None else None

    incident = Incident.objects.filter(
        ticket_number=number,
        requester=user,
        deleted_at__isnull=True,
    ).first()
    if incident is not None:
        return "incident", incident

    ticket = ServiceRequest.objects.filter(
        ticketNumber=number,
        requester=user,
        ticket_type="SERVICE",
        deleted_at__isnull=True,
    ).first()
    return ("service_request", ticket) if ticket is not None else None


def _ticket_number(kind, ticket):
    return (
        ticket.ticket_number
        if kind == "incident"
        else ticket.ticketNumber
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
    public_messages = TicketPublicMessage.objects.filter(
        **owner_filter
    ).order_by("created_at", "pk")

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
            message.created_at,
            "public_message",
            message.pk,
            {
                "at": message.created_at,
                "label": "Public message",
                "note": message.body,
                "type": "public_message",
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
        summary="List updates for an owned ticket",
        description=(
            "Returns recorded status changes and explicitly public messages "
            "for the authenticated requester's ticket, newest first. Internal "
            "work notes are not included. Older status history may be "
            "incomplete; no missing events are inferred."
        ),
        responses={
            200: TicketUpdatesResponseSerializer,
            401: OpenApiResponse(description="Authentication is required."),
            404: OpenApiResponse(
                description="Ticket not found or not owned by the requester.",
                response=OpenApiTypes.OBJECT,
            ),
        },
    )
    def get(self, request, ticket_number):
        found = _find_owned_ticket(request.user, ticket_number)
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
        summary="Add a public message to an owned ticket",
        request=PublicMessageCreateSerializer,
        responses={
            201: TicketTimelineEntrySerializer,
            400: OpenApiResponse(description="The message is blank or too long."),
            401: OpenApiResponse(description="Authentication is required."),
            404: OpenApiResponse(
                description="Ticket not found or not owned by the requester.",
                response=OpenApiTypes.OBJECT,
            ),
        },
    )
    def post(self, request, ticket_number):
        found = _find_owned_ticket(request.user, ticket_number)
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
        event = {
            "at": message.created_at,
            "label": "Public message",
            "note": message.body,
            "type": "public_message",
        }
        return Response(event, status=status.HTTP_201_CREATED)
