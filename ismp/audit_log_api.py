"""Administrator-only, read-only access to the ticket audit log (Sprint 6).

GET audit-log/           paginated list, newest first, with filters
GET audit-log/<id>/      one entry, with a little ticket context
GET audit-log/actions/   the action types that exist, for the filter dropdown
GET audit-log/actors/    the people who appear in the log, for the actor dropdown

Entries of tickets in the bin are included on purpose: the log must keep
telling the story of a ticket after someone deletes it.
"""

from datetime import datetime, time, timedelta

from django.db.models import Max, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_field,
)
from rest_framework import serializers, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.models import TicketAuditEntry
from ismp.oidc_auth import ISMPAdminRequired, ISMPBearerRequired


def action_label(action):
    return action.replace("_", " ").capitalize()


def ticket_of(entry):
    return entry.incident or entry.service_request


class AuditEntrySerializer(serializers.ModelSerializer):
    kind = serializers.SerializerMethodField()
    ticket_number = serializers.SerializerMethodField()
    ticket_deleted = serializers.SerializerMethodField()
    action_label = serializers.SerializerMethodField()
    actor_id = serializers.IntegerField(read_only=True, allow_null=True)

    class Meta:
        model = TicketAuditEntry
        fields = [
            "id",
            "ticket_number",
            "kind",
            "ticket_deleted",
            "action",
            "action_label",
            "field",
            "old_value",
            "new_value",
            "reason",
            "actor_id",
            "actor_name",
            "actor_role",
            "created_at",
        ]

    @extend_schema_field(serializers.CharField())
    def get_kind(self, obj):
        return "incident" if obj.incident_id else "service"

    @extend_schema_field(serializers.CharField())
    def get_ticket_number(self, obj):
        if obj.ticket_number:
            return obj.ticket_number
        ticket = ticket_of(obj)
        return getattr(ticket, "ticket_number", None) or getattr(
            ticket, "ticketNumber", ""
        )

    @extend_schema_field(serializers.BooleanField())
    def get_ticket_deleted(self, obj):
        return ticket_of(obj).deleted_at is not None

    @extend_schema_field(serializers.CharField())
    def get_action_label(self, obj):
        return action_label(obj.action)


class AuditEntryDetailSerializer(AuditEntrySerializer):
    ticket_title = serializers.SerializerMethodField()
    ticket_status = serializers.SerializerMethodField()

    class Meta(AuditEntrySerializer.Meta):
        fields = [
            *AuditEntrySerializer.Meta.fields,
            "ticket_title",
            "ticket_status",
        ]

    @extend_schema_field(serializers.CharField())
    def get_ticket_title(self, obj):
        ticket = ticket_of(obj)
        return ticket.title or getattr(ticket, "category", "")

    @extend_schema_field(serializers.CharField())
    def get_ticket_status(self, obj):
        return ticket_of(obj).status


class AuditLogPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


def _parse_day(raw, name, errors):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        day = parse_date(raw)
    except ValueError:
        day = None
    if day is None:
        errors[name] = "Use a date in the form YYYY-MM-DD."
    return day


def _start_of_day(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def apply_filters(queryset, params):
    """Narrow the log by the query string. Returns ``(queryset, errors)``."""

    errors = {}

    ticket = (params.get("ticket") or "").strip()
    if ticket:
        queryset = queryset.filter(ticket_number__iexact=ticket)

    actions = [
        part.strip()
        for part in (params.get("action") or "").split(",")
        if part.strip()
    ]
    if actions:
        queryset = queryset.filter(action__in=actions)

    actor = (params.get("actor") or "").strip()
    if actor:
        if actor.isdigit():
            queryset = queryset.filter(actor_id=int(actor))
        else:
            errors["actor"] = "Actor must be a valid user ID."

    date_from = _parse_day(params.get("date_from"), "date_from", errors)
    date_to = _parse_day(params.get("date_to"), "date_to", errors)
    if date_from and date_to and date_from > date_to:
        errors["date_to"] = "The end date cannot be before the start date."
    if not errors:
        if date_from:
            queryset = queryset.filter(created_at__gte=_start_of_day(date_from))
        if date_to:
            queryset = queryset.filter(
                created_at__lt=_start_of_day(date_to + timedelta(days=1))
            )

    search = (params.get("search") or "").strip()
    if search:
        queryset = queryset.filter(
            Q(ticket_number__icontains=search)
            | Q(action__icontains=search)
            | Q(actor_name__icontains=search)
            | Q(field__icontains=search)
            | Q(old_value__icontains=search)
            | Q(new_value__icontains=search)
            | Q(reason__icontains=search)
        )

    return queryset, errors


def base_queryset():
    return TicketAuditEntry.objects.select_related("incident", "service_request")


class AuditLogListView(APIView):
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Audit Log"],
        summary="List audit log entries (Administrator)",
        description=(
            "Read-only. Newest first. Includes entries of tickets that are "
            "in the bin (see ticket_deleted)."
        ),
        parameters=[
            OpenApiParameter("ticket", OpenApiTypes.STR, description="Exact ticket number."),
            OpenApiParameter("action", OpenApiTypes.STR, description="One or more action types, comma separated."),
            OpenApiParameter("actor", OpenApiTypes.INT, description="User ID of the actor."),
            OpenApiParameter("date_from", OpenApiTypes.DATE, description="First day, YYYY-MM-DD."),
            OpenApiParameter("date_to", OpenApiTypes.DATE, description="Last day, YYYY-MM-DD."),
            OpenApiParameter("search", OpenApiTypes.STR, description="Matches ticket number, action, actor, field, values and reason."),
            OpenApiParameter("page", OpenApiTypes.INT),
            OpenApiParameter("page_size", OpenApiTypes.INT),
        ],
        responses={
            200: AuditEntrySerializer(many=True),
            400: OpenApiResponse(description="An invalid filter value."),
            403: OpenApiResponse(description="Not an Administrator."),
        },
    )
    def get(self, request):
        queryset, errors = apply_filters(base_queryset(), request.query_params)
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)
        queryset = queryset.order_by("-created_at", "-id")
        paginator = AuditLogPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(
            AuditEntrySerializer(page, many=True).data
        )


class AuditLogDetailView(APIView):
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Audit Log"],
        summary="One audit log entry (Administrator)",
        responses={
            200: AuditEntryDetailSerializer,
            403: OpenApiResponse(description="Not an Administrator."),
            404: OpenApiResponse(description="No such entry."),
        },
    )
    def get(self, request, pk):
        entry = get_object_or_404(base_queryset(), pk=pk)
        return Response(AuditEntryDetailSerializer(entry).data)


class AuditLogActionsView(APIView):
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Audit Log"],
        summary="Action types present in the audit log (Administrator)",
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        actions = sorted(
            TicketAuditEntry.objects.order_by()
            .values_list("action", flat=True)
            .distinct()
        )
        return Response(
            {
                "actions": [
                    {"value": value, "label": action_label(value)}
                    for value in actions
                ]
            }
        )


class AuditLogActorsView(APIView):
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Audit Log"],
        summary="People who appear in the audit log (Administrator)",
        description=(
            "For the actor filter dropdown. One row per person, using the "
            "name and role recorded on their most recent entry. System "
            "events have no actor and are not listed."
        ),
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="Not an Administrator."),
        },
    )
    def get(self, request):
        latest_ids = [
            row["latest_id"]
            for row in TicketAuditEntry.objects.order_by()
            .filter(actor_id__isnull=False)
            .values("actor_id")
            .annotate(latest_id=Max("id"))
        ]
        rows = TicketAuditEntry.objects.filter(id__in=latest_ids).values(
            "actor_id", "actor_name", "actor_role"
        )
        actors = sorted(
            (
                {
                    "id": row["actor_id"],
                    "name": row["actor_name"] or f"User {row['actor_id']}",
                    "role": row["actor_role"],
                }
                for row in rows
            ),
            key=lambda actor: (actor["name"].lower(), actor["id"]),
        )
        return Response({"actors": actors})