"""Issuance and returns: what is out on loan, to whom, and when it is due back.

GET  issuance/               the issue register, with the numbers for its cards
POST issuance/               record an issue: hand something over with no request
POST issuance/<id>/return/   confirm the return of an issue recorded this way

Every loan of stock (not a venue, which is booked on the calendar) is one line
here, whether it came from an approved request or was handed over directly.
A line from a request is issued and returned with that request's own steps
(provide and complete), so the request and the register always agree.

Who sees what is the same as the register: an administrator sees every
department, a department head their own department on every campus, and a
supervisor or officer their own campus and department.
"""

from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    get_queue_scope,
    role_for,
)
from ismp.models import Resource, ResourceAllocation
from ismp.oidc_auth import ISMPBearerRequired
from ismp.resource_allocation import (
    CONDITIONS,
    free_units,
    peak_holds,
    return_allocation,
    reserve,
    usable_units,
)
from ismp.resources import CanUseRegister

OVERRIDE_ROLES = {ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD}
HOLDING = ResourceAllocation.HOLDING
RETURNED_WINDOW_DAYS = 30
MAX_ISSUE_DAYS = 365

STATUS_RESERVED = "reserved"
STATUS_IN_USE = "in_use"
STATUS_DUE_TODAY = "due_today"
STATUS_OVERDUE = "overdue"
STATUS_RETURNED = "returned"
STATUS_FILTERS = (
    STATUS_RESERVED,
    STATUS_IN_USE,
    STATUS_DUE_TODAY,
    STATUS_OVERDUE,
    STATUS_RETURNED,
)


def issue_status(allocation, today):
    """The state a line is in, by the calendar day in the school's own time zone."""
    if allocation.status == ResourceAllocation.STATUS_RETURNED:
        return STATUS_RETURNED
    if allocation.status == ResourceAllocation.STATUS_RESERVED:
        return STATUS_RESERVED
    if allocation.ends_at is not None:
        due = timezone.localtime(allocation.ends_at).date()
        if due < today:
            return STATUS_OVERDUE
        if due == today:
            return STATUS_DUE_TODAY
    return STATUS_IN_USE


def _holder(allocation):
    """Who has it, and from which department."""
    ticket = allocation.service_request
    if allocation.holder_name:
        return allocation.holder_name, allocation.holder_department
    if ticket is None:
        return "", ""
    department = ""
    profile = getattr(ticket.requester, "profile", None) if ticket.requester_id else None
    if profile is not None and profile.department_id:
        department = profile.department.name
    return ticket.reportedBy, department


def serialize_issue(allocation, today):
    ticket = allocation.service_request
    holder, department = _holder(allocation)
    resource = allocation.resource
    return {
        "id": allocation.pk,
        "issue_code": allocation.issue_code,
        "resource_id": resource.pk,
        "resource": resource.name,
        "code": resource.code,
        "quantity": allocation.quantity,
        "holder": holder,
        "holder_department": department,
        "campus_id": resource.campus_id,
        "campus": resource.campus.name,
        "department_id": resource.department_id,
        "department": resource.department.name,
        "issued_at": allocation.issued_at,
        "starts_at": allocation.starts_at,
        "due_at": allocation.ends_at,
        "status": issue_status(allocation, today),
        "source": "request" if ticket is not None else "direct",
        "ticket_number": allocation.ticket_number,
        "request_title": ticket.title if ticket is not None else "",
        # A line from a request is moved along by the request's own steps, which
        # need somebody to have accepted it.
        "request_ready": bool(ticket and ticket.assigned_to_id and ticket.accepted_at),
        "returned_at": allocation.returned_at,
        "condition": allocation.condition,
        "over_capacity": allocation.over_capacity,
        "override_reason": allocation.override_reason,
        "notes": allocation.notes,
    }


def _stock(scope):
    """Resources lent by the piece. A venue is booked on the calendar instead."""
    return Resource.objects.select_related("campus", "department").filter(
        is_bookable=False, **scope
    )


def _lines(resources):
    return ResourceAllocation.objects.select_related(
        "resource__campus",
        "resource__department",
        "service_request__requester__profile__department",
    ).filter(resource__in=resources)


# --- The register -----------------------------------------------------------


class IssueListView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="The issue and return register",
        parameters=[
            OpenApiParameter("campus", OpenApiTypes.INT, required=False),
            OpenApiParameter("department", OpenApiTypes.INT, required=False),
            OpenApiParameter("status", OpenApiTypes.STR, required=False),
            OpenApiParameter("search", OpenApiTypes.STR, required=False),
            OpenApiParameter("include_returned", OpenApiTypes.BOOL, required=False),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        profile, scope = get_queue_scope(request.user)
        params = request.query_params
        resources = _stock(scope)
        for key, field in (("campus", "campus_id"), ("department", "department_id")):
            raw = (params.get(key) or "").strip()
            if raw:
                if not raw.isdigit():
                    raise ValidationError({key: [f"Use the number of the {key}."]})
                resources = resources.filter(**{field: int(raw)})

        wanted = (params.get("status") or "").strip()
        if wanted and wanted not in STATUS_FILTERS:
            raise ValidationError({"status": ["That is not a state an issue can be in."]})

        lines = _lines(resources)
        returned_since = timezone.now() - timedelta(days=RETURNED_WINDOW_DAYS)
        show_returned = (params.get("include_returned") or "").lower() == "true" or wanted == STATUS_RETURNED
        active = Q(status__in=HOLDING)
        if show_returned:
            active |= Q(status=ResourceAllocation.STATUS_RETURNED, returned_at__gte=returned_since)
        lines = lines.filter(active)

        search = (params.get("search") or "").strip()
        if search:
            digits = search.upper().removeprefix("ISS-")
            query = (
                Q(resource__name__icontains=search)
                | Q(holder_name__icontains=search)
                | Q(ticket_number__icontains=search)
                | Q(service_request__reportedBy__icontains=search)
            )
            if digits.isdigit():
                query |= Q(pk=int(digits))
            lines = lines.filter(query)

        today = timezone.localdate()
        rows = [serialize_issue(line, today) for line in lines.order_by("-issued_at", "-starts_at", "-id")]
        if wanted:
            rows = [row for row in rows if row["status"] == wanted]

        out = [row for row in rows if row["status"] in (STATUS_IN_USE, STATUS_DUE_TODAY, STATUS_OVERDUE)]
        return Response(
            {
                "summary": {
                    "out": len(out),
                    "units_out": sum(row["quantity"] for row in out),
                    "due_today": sum(1 for row in rows if row["status"] == STATUS_DUE_TODAY),
                    "overdue": sum(1 for row in rows if row["status"] == STATUS_OVERDUE),
                    "reserved": sum(1 for row in rows if row["status"] == STATUS_RESERVED),
                },
                "scope": {
                    "role": role_for(request.user) or profile.role,
                    "can_issue": True,
                    "can_override": role_for(request.user) in OVERRIDE_ROLES,
                },
                "results": rows,
            }
        )

    @extend_schema(
        tags=["Resources"],
        summary="Record an issue (hand something over without a request)",
        request=None,
        responses={201: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        profile, scope = get_queue_scope(request.user)
        serializer = IssueSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        now = timezone.now()

        with transaction.atomic():
            resource = (
                _stock(scope)
                .select_for_update(of=("self",))
                .filter(pk=data["resource"], is_active=True)
                .first()
            )
            if resource is None:
                raise ValidationError({"resource": ["Choose something you can issue."]})
            due = data.get("due_at")
            free = free_units(resource, now, due)
            quantity = data["quantity"]
            override_reason = data["override_reason"]
            short = quantity > free
            if short:
                can_override = role_for(request.user) in OVERRIDE_ROLES
                body = {
                    "detail": (
                        f"Only {free} of {usable_units(resource)} {resource.name} are free "
                        f"for that time, and {quantity} are being issued."
                    ),
                    "capacity": {
                        "resource": resource.name,
                        "asked": quantity,
                        "free": free,
                        "usable": usable_units(resource),
                        "held": peak_holds(resource, now, due),
                        "can_override": can_override,
                    },
                }
                if not override_reason:
                    return Response(body, status=status.HTTP_409_CONFLICT)
                if not can_override:
                    raise PermissionDenied(
                        "Only an administrator or a department head can issue more than is free."
                    )
            allocation = reserve(
                resource,
                None,
                request.user,
                quantity,
                now,
                due,
                override_reason=override_reason if short else "",
                overridden_by=request.user,
                title=f"Issued to {data['holder_name']}",
                notes=data["notes"],
            )
            allocation.status = ResourceAllocation.STATUS_ISSUED
            allocation.issued_at = now
            allocation.issued_by = request.user
            allocation.holder_name = data["holder_name"]
            allocation.holder_department = data["holder_department"]
            allocation.save(
                update_fields=[
                    "status",
                    "issued_at",
                    "issued_by",
                    "holder_name",
                    "holder_department",
                    "updated_at",
                ]
            )
        allocation = _lines([resource]).get(pk=allocation.pk)
        return Response(
            serialize_issue(allocation, timezone.localdate()), status=status.HTTP_201_CREATED
        )


class IssueSerializer(serializers.Serializer):
    resource = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1, max_value=1_000_000)
    holder_name = serializers.CharField(max_length=150)
    holder_department = serializers.CharField(max_length=150, required=False, allow_blank=True)
    due_at = serializers.DateTimeField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    override_reason = serializers.CharField(required=False, allow_blank=True, max_length=1000)

    def validate_holder_name(self, value):
        name = value.strip()
        if not name:
            raise serializers.ValidationError("Say who it is being issued to.")
        return name

    def validate(self, attrs):
        due = attrs.get("due_at")
        if due is not None:
            now = timezone.now()
            if due <= now:
                raise serializers.ValidationError({"due_at": ["Choose a due time that is still to come."]})
            if due - now > timedelta(days=MAX_ISSUE_DAYS):
                raise serializers.ValidationError({"due_at": ["Choose a due time within a year."]})
        attrs["holder_department"] = (attrs.get("holder_department") or "").strip()
        attrs["notes"] = (attrs.get("notes") or "").strip()
        attrs["override_reason"] = (attrs.get("override_reason") or "").strip()
        return attrs


# --- Confirming a return ----------------------------------------------------


class ReturnSerializer(serializers.Serializer):
    condition = serializers.ChoiceField(
        choices=sorted(CONDITIONS),
        error_messages={"invalid_choice": "Say what condition it came back in."},
    )
    note = serializers.CharField(required=False, allow_blank=True, max_length=2000)


class IssueReturnView(APIView):
    """Confirm the return of an issue that had no request behind it."""

    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="Confirm the return of a directly issued item",
        request=ReturnSerializer,
        responses=OpenApiTypes.OBJECT,
    )
    def post(self, request, pk):
        _, scope = get_queue_scope(request.user)
        serializer = ReturnSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        condition = serializer.validated_data["condition"]
        note = (serializer.validated_data.get("note") or "").strip()

        with transaction.atomic():
            allocation = get_object_or_404(
                ResourceAllocation.objects.select_for_update(of=("self",)).filter(
                    resource__in=_stock(scope)
                ),
                pk=pk,
            )
            if allocation.service_request_id:
                raise ValidationError(
                    {"detail": ["This item came from a request. Complete the request to take it back."]}
                )
            if allocation.status != ResourceAllocation.STATUS_ISSUED:
                raise ValidationError({"detail": ["This item is not out on loan."]})
            return_allocation(allocation, request.user, timezone.now(), condition, note)
        allocation = _lines([allocation.resource]).get(pk=allocation.pk)
        return Response(serialize_issue(allocation, timezone.localdate()))
