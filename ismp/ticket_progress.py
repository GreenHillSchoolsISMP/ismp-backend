"""Authenticated requester-owned ticket progress details."""

from django.core.exceptions import ObjectDoesNotExist
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.models import Incident, ServiceRequest
from ismp.oidc_auth import ISMPBearerRequired
from ismp.sla_display import requester_sla_fields
from ismp.ticket_closure_info import closed_by, closure_fields, was_reopened
from ismp.ticket_progress_tracker import STAGES, get_tracker_progress
from ismp.ticket_state import get_state, get_state_label
from ismp.views import (
    DEFAULT_PROGRESS,
    INCIDENT_PROGRESS,
    SERVICE_PROGRESS,
)


class TicketPersonSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()


class TicketTrackerStageSerializer(serializers.Serializer):
    stage = serializers.ChoiceField(
        choices=STAGES
    )
    reached = serializers.BooleanField()


class TicketTrackerEventSerializer(serializers.Serializer):
    stage = serializers.ChoiceField(
        choices=STAGES
    )
    status = serializers.CharField(allow_null=True, allow_blank=True)
    timestamp = serializers.DateTimeField(allow_null=True)


class TicketProgressDetailsSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=("incident", "service_request"))
    ticket_number = serializers.CharField()
    title = serializers.CharField()
    status = serializers.CharField()
    state = serializers.CharField(allow_null=True)
    state_label = serializers.CharField(allow_blank=True)
    progress_message = serializers.CharField()
    assignee = TicketPersonSerializer(allow_null=True)
    requester = TicketPersonSerializer(allow_null=True)
    location = serializers.CharField(allow_blank=True)
    department = serializers.CharField(allow_null=True)
    category = serializers.CharField(allow_blank=True, allow_null=True)
    priority = serializers.CharField(allow_null=True)
    urgency = serializers.CharField(allow_blank=True)
    description = serializers.CharField()
    current_stage = serializers.ChoiceField(
        choices=STAGES,
        allow_null=True,
    )
    stages = TicketTrackerStageSerializer(many=True)
    timeline = TicketTrackerEventSerializer(many=True)
    current_stage_timestamp = serializers.DateTimeField(allow_null=True)
    history_complete = serializers.BooleanField()


def _person_details(user):
    if user is None:
        return None
    try:
        profile = user.profile
    except ObjectDoesNotExist:
        profile = None

    name = (
        profile.full_name
        if profile is not None and profile.full_name
        else user.get_full_name().strip()
    )
    return {
        "id": user.pk,
        "name": name or user.get_username(),
    }


def _incident_payload(incident):
    return {
        "kind": "incident",
        "ticket_number": incident.ticket_number,
        "title": incident.title,
        "status": incident.status,
        "state": get_state(incident.status),
        "state_label": get_state_label(incident.status),
        "progress_message": INCIDENT_PROGRESS.get(
            incident.status,
            DEFAULT_PROGRESS,
        ),
        "assignee": _person_details(incident.assigned_to),
        "requester": _person_details(incident.requester),
        "location": incident.location,
        "department": (
            incident.department.name if incident.department_id else None
        ),
        "category": incident.category.name if incident.category_id else None,
        "priority": incident.priority,
        "urgency": "",
        "description": incident.description,
        **requester_sla_fields(incident),
        **get_tracker_progress("incident", incident),
        **closure_fields(incident),
        "closed_by": closed_by("incident", incident),
        "was_reopened": was_reopened("incident", incident),
    }


def _service_request_payload(ticket):
    return {
        "kind": "service_request",
        "ticket_number": ticket.ticketNumber,
        "title": ticket.title or ticket.category,
        "status": ticket.status,
        "state": get_state(ticket.status),
        "state_label": get_state_label(ticket.status),
        "progress_message": SERVICE_PROGRESS.get(
            ticket.status,
            DEFAULT_PROGRESS,
        ),
        "assignee": _person_details(ticket.assigned_to),
        "requester": _person_details(ticket.requester),
        "location": ticket.service_location,
        "department": (
            ticket.department.name if ticket.department_id else None
        ),
        "category": ticket.category,
        "priority": None,
        "urgency": ticket.urgency,
        "description": ticket.description,
        **requester_sla_fields(ticket),
        **get_tracker_progress("service", ticket),
        **closure_fields(ticket),
        "closed_by": closed_by("service", ticket),
        "was_reopened": was_reopened("service", ticket),
    }


class TicketProgressDetailsView(APIView):
    permission_classes = [ISMPBearerRequired, IsAuthenticated]

    @extend_schema(
        tags=["Tickets"],
        operation_id="get_owned_ticket_progress_details",
        summary="Get progress details for an owned ticket",
        description=(
            "Returns the authenticated requester's Incident or Service "
            "Request details. Tickets that do not belong to the requester "
            "are indistinguishable from missing tickets. The four-stage "
            "tracker uses status audit records. ``history_complete`` is "
            "false for legacy tickets created before status tracking began; "
            "unknown historical timestamps are omitted rather than inferred."
        ),
        responses={
            200: TicketProgressDetailsSerializer,
            401: OpenApiResponse(description="Authentication is required."),
            403: OpenApiResponse(description="Authentication is required."),
            404: OpenApiResponse(
                description="Ticket not found or not owned by the requester.",
                response=OpenApiTypes.OBJECT,
            ),
        },
    )
    def get(self, request, ticket_number):
        number = ticket_number.strip()
        prefix = number.upper()

        incident = None
        service_request = None
        if prefix.startswith("INC-"):
            incident = (
                Incident.objects.select_related(
                    "requester__profile",
                    "assigned_to__profile",
                    "department",
                    "category",
                )
                .filter(
                    ticket_number=number,
                    requester=request.user,
                    deleted_at__isnull=True,
                )
                .first()
            )
        elif prefix.startswith("REQ-"):
            service_request = (
                ServiceRequest.objects.select_related(
                    "requester__profile",
                    "assigned_to__profile",
                    "department",
                )
                .filter(
                    ticketNumber=number,
                    requester=request.user,
                    ticket_type="SERVICE",
                    deleted_at__isnull=True,
                )
                .first()
            )
        else:
            incident = (
                Incident.objects.select_related(
                    "requester__profile",
                    "assigned_to__profile",
                    "department",
                    "category",
                )
                .filter(
                    ticket_number=number,
                    requester=request.user,
                    deleted_at__isnull=True,
                )
                .first()
            )
            if incident is None:
                service_request = (
                    ServiceRequest.objects.select_related(
                        "requester__profile",
                        "assigned_to__profile",
                        "department",
                    )
                    .filter(
                        ticketNumber=number,
                        requester=request.user,
                        ticket_type="SERVICE",
                        deleted_at__isnull=True,
                    )
                    .first()
                )

        if incident is not None:
            return Response(_incident_payload(incident))
        if service_request is not None:
            return Response(_service_request_payload(service_request))

        return Response(
            {"detail": "Ticket not found."},
            status=status.HTTP_404_NOT_FOUND,
        )
