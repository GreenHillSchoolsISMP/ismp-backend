"""Bookings and the calendar: venues and teams reserved for a time.

GET  bookings/calendar/                the bookings in a date range, the venues
                                       and who holds them today, and recent bookings
POST bookings/                         book a venue straight on the calendar
POST bookings/<id>/cancel/             cancel a booking made on the calendar
GET  scheduling-rules/                 each department's setup time around bookings
PATCH scheduling-rules/<department>/   change it

A venue or a team is a resource that is booked for a time. A booking is an
allocation of one unit of it, so a booking made from an approved request and one
made on the calendar sit side by side and can never clash. Each keeps clear the
setup time (the buffer) that was in force when it was made.

Who sees what is the same as the register: an administrator sees every
department, a department head their own department on every campus, and a
supervisor or officer their own campus and department. A booking that would
clash is refused, unless an administrator or a department head says why it must
go ahead.
"""

from datetime import timedelta

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import Department, Resource, ResourceAllocation, SchedulingRule
from ismp.oidc_auth import ISMPBearerRequired
from ismp.resource_allocation import (
    DEFAULT_BUFFER,
    HOLDING,
    clash_summary,
    clashing_allocations,
    department_buffers,
    effective_buffers,
    reserve,
    usable_units,
)
from ismp.resources import CanUseRegister

OVERRIDE_ROLES = {ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD}
CANCEL_ANY_ROLES = {ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD, ROLE_SUPERVISOR}

MAX_RANGE_DAYS = 62
MAX_BOOKING_DAYS = 31
MAX_BUFFER_MINUTES = 240
RECENT_LIMIT = 5
# A booking's setup time can stretch a little past its edges on the calendar.
EDGE_CUSHION = timedelta(minutes=MAX_BUFFER_MINUTES)


def _moment(raw, name):
    """An ISO date and time from the client, as an aware datetime."""
    if not raw:
        raise ValidationError({name: ["Give a date and time."]})
    parsed = parse_datetime(raw) if isinstance(raw, str) else None
    if parsed is None:
        raise ValidationError({name: ["That is not a date and time."]})
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def _name_of(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    return (
        (profile.full_name if profile is not None else "")
        or user.get_full_name().strip()
        or user.get_username()
    )


def serialize_booking(allocation):
    ticket = allocation.service_request
    resource = allocation.resource
    return {
        "id": allocation.pk,
        "resource_id": resource.pk,
        "resource": resource.name,
        "code": resource.code,
        "campus_id": resource.campus_id,
        "campus": resource.campus.name,
        "department_id": resource.department_id,
        "department": resource.department.name,
        "title": allocation.title or (ticket.title if ticket else ""),
        "notes": allocation.notes,
        "starts_at": allocation.starts_at,
        "ends_at": allocation.ends_at,
        "buffer_before_minutes": allocation.buffer_before_minutes,
        "buffer_after_minutes": allocation.buffer_after_minutes,
        "status": allocation.status,
        "source": "request" if allocation.service_request_id else "direct",
        "ticket_number": allocation.ticket_number,
        "booked_by": _name_of(allocation.reserved_by) or (ticket.reportedBy if ticket else ""),
        "reserved_at": allocation.reserved_at,
        "over_capacity": allocation.over_capacity,
        "override_reason": allocation.override_reason,
    }


def _bookable(scope):
    return Resource.objects.select_related("campus", "department").filter(
        is_bookable=True, is_active=True, **scope
    )


def _bookings(resources):
    return ResourceAllocation.objects.select_related(
        "resource__campus", "resource__department", "service_request", "reserved_by__profile"
    ).filter(resource__in=resources, status__in=HOLDING)


# --- The calendar -----------------------------------------------------------


class BookingCalendarView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="The bookings calendar",
        parameters=[
            OpenApiParameter("from", OpenApiTypes.DATETIME, required=True),
            OpenApiParameter("to", OpenApiTypes.DATETIME, required=True),
            OpenApiParameter("campus", OpenApiTypes.INT, required=False),
            OpenApiParameter("department", OpenApiTypes.INT, required=False),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        profile, scope = get_queue_scope(request.user)
        start = _moment(request.query_params.get("from"), "from")
        end = _moment(request.query_params.get("to"), "to")
        if end <= start:
            raise ValidationError({"to": ["The end must be after the start."]})
        if end - start > timedelta(days=MAX_RANGE_DAYS):
            raise ValidationError({"to": [f"Ask for at most {MAX_RANGE_DAYS} days at a time."]})

        resources = _bookable(scope)
        for key, field in (("campus", "campus_id"), ("department", "department_id")):
            raw = (request.query_params.get(key) or "").strip()
            if raw:
                if not raw.isdigit():
                    raise ValidationError({key: [f"Use the number of the {key}."]})
                resources = resources.filter(**{field: int(raw)})
        resources = list(resources)
        in_range = [
            booking
            for booking in _bookings(resources).filter(
                starts_at__lt=end + EDGE_CUSHION
            )
            if booking.ends_at is None or booking.ends_at > start - EDGE_CUSHION
        ]

        now = timezone.now()
        local = timezone.localtime(now)
        day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        today = [
            booking
            for booking in _bookings(resources).filter(starts_at__lt=day_end)
            if booking.ends_at is None or booking.ends_at > day_start
        ]

        venues = []
        for resource in resources:
            mine = sorted(
                (b for b in today if b.resource_id == resource.pk),
                key=lambda b: b.starts_at,
            )
            before, after = effective_buffers(resource)
            venues.append(
                {
                    "id": resource.pk,
                    "code": resource.code,
                    "name": resource.name,
                    "campus_id": resource.campus_id,
                    "campus": resource.campus.name,
                    "department_id": resource.department_id,
                    "department": resource.department.name,
                    "booked_now": any(
                        b.starts_at <= now and (b.ends_at is None or b.ends_at > now)
                        for b in mine
                    ),
                    "today": [
                        {
                            "id": b.pk,
                            "title": b.title or (b.service_request.title if b.service_request else ""),
                            "starts_at": b.starts_at,
                            "ends_at": b.ends_at,
                        }
                        for b in mine
                    ],
                    "buffer_before_minutes": before,
                    "buffer_after_minutes": after,
                }
            )

        recent = (
            _bookings(resources)
            .order_by("-reserved_at", "-id")[:RECENT_LIMIT]
        )
        return Response(
            {
                "from": start,
                "to": end,
                "scope": {
                    "role": role_for(request.user) or profile.role,
                    "can_book": bool(resources),
                    "can_override": role_for(request.user) in OVERRIDE_ROLES,
                },
                "venues": venues,
                "bookings": [
                    serialize_booking(b) for b in sorted(in_range, key=lambda b: b.starts_at)
                ],
                "recent": [serialize_booking(b) for b in recent],
            }
        )


# --- Making and cancelling a booking ----------------------------------------


class BookingSerializer(serializers.Serializer):
    resource = serializers.IntegerField()
    title = serializers.CharField(max_length=200)
    starts_at = serializers.DateTimeField()
    ends_at = serializers.DateTimeField()
    notes = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    override_reason = serializers.CharField(required=False, allow_blank=True, max_length=1000)

    def validate_title(self, value):
        title = value.strip()
        if not title:
            raise serializers.ValidationError("Say what the booking is for.")
        return title

    def validate(self, attrs):
        if attrs["ends_at"] <= attrs["starts_at"]:
            raise serializers.ValidationError({"ends_at": ["The end must be after the start."]})
        if attrs["ends_at"] - attrs["starts_at"] > timedelta(days=MAX_BOOKING_DAYS):
            raise serializers.ValidationError(
                {"ends_at": [f"A booking can last at most {MAX_BOOKING_DAYS} days."]}
            )
        if attrs["ends_at"] <= timezone.now():
            raise serializers.ValidationError({"starts_at": ["Choose a time that is not already over."]})
        attrs["override_reason"] = (attrs.get("override_reason") or "").strip()
        attrs["notes"] = (attrs.get("notes") or "").strip()
        return attrs


class BookingCreateView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="Book a venue on the calendar",
        request=BookingSerializer,
        responses={201: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        profile, scope = get_queue_scope(request.user)
        serializer = BookingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        with transaction.atomic():
            resource = (
                _bookable(scope)
                .select_for_update(of=("self",))
                .filter(pk=data["resource"])
                .first()
            )
            if resource is None:
                raise ValidationError(
                    {"resource": ["Choose a venue you can book."]}
                )
            clashes = clashing_allocations(resource, data["starts_at"], data["ends_at"])
            held = sum(item.quantity for item in clashes)
            over = held + 1 > usable_units(resource)
            override_reason = data["override_reason"]
            if over:
                can_override = role_for(request.user) in OVERRIDE_ROLES
                body = {
                    "detail": f"{resource.name} is already booked at those times.",
                    "clashes": clash_summary(clashes),
                    "can_override": can_override,
                }
                if not override_reason:
                    return Response(body, status=status.HTTP_409_CONFLICT)
                if not can_override:
                    raise PermissionDenied(
                        "Only an administrator or a department head can book over a clash."
                    )
            booking = reserve(
                resource,
                None,
                request.user,
                1,
                data["starts_at"],
                data["ends_at"],
                override_reason=override_reason if over else "",
                overridden_by=request.user,
                title=data["title"],
                notes=data["notes"],
            )
        booking = _bookings([resource]).get(pk=booking.pk)
        return Response(serialize_booking(booking), status=status.HTTP_201_CREATED)


class CancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=1000)


class BookingCancelView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="Cancel a booking made on the calendar",
        request=CancelSerializer,
        responses=OpenApiTypes.OBJECT,
    )
    def post(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        serializer = CancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = (serializer.validated_data.get("reason") or "").strip()

        with transaction.atomic():
            booking = get_object_or_404(
                ResourceAllocation.objects.select_for_update(of=("self",)).filter(
                    resource__in=_bookable(scope)
                ),
                pk=pk,
            )
            if booking.service_request_id:
                raise ValidationError(
                    {"detail": ["This booking comes from a request. Decline the request instead."]}
                )
            if booking.status != ResourceAllocation.STATUS_RESERVED:
                raise ValidationError({"detail": ["This booking is already over or cancelled."]})
            if booking.reserved_by_id != request.user.pk and role_for(request.user) not in CANCEL_ANY_ROLES:
                raise PermissionDenied("Only whoever made the booking, or a supervisor, can cancel it.")
            booking.status = ResourceAllocation.STATUS_RELEASED
            booking.return_note = reason
            booking.returned_at = timezone.now()
            booking.returned_by = request.user
            booking.save(
                update_fields=["status", "return_note", "returned_at", "returned_by", "updated_at"]
            )
        booking = ResourceAllocation.objects.select_related(
            "resource__campus", "resource__department", "service_request", "reserved_by__profile"
        ).get(pk=booking.pk)
        return Response(serialize_booking(booking))


# --- Setup time -------------------------------------------------------------


class RuleSerializer(serializers.Serializer):
    buffer_before_minutes = serializers.IntegerField(min_value=0, max_value=MAX_BUFFER_MINUTES)
    buffer_after_minutes = serializers.IntegerField(min_value=0, max_value=MAX_BUFFER_MINUTES)


def _rule_row(department, profile, scope=None):
    rule = SchedulingRule.objects.filter(department=department).first()
    before, after = department_buffers(department.pk)
    if access.placements_enabled():
        acting = role_for(profile.user)
        if acting == ROLE_ADMINISTRATOR:
            can_edit = True
        elif acting == ROLE_DEPARTMENT_HEAD:
            can_edit = bool(scope is not None and scope.allow(department_id=department.pk))
        else:
            can_edit = False
    else:
        can_edit = profile.role == ROLE_ADMINISTRATOR or (
            profile.role == ROLE_DEPARTMENT_HEAD and profile.department_id == department.pk
        )
    return {
        "department_id": department.pk,
        "department": department.name,
        "buffer_before_minutes": before,
        "buffer_after_minutes": after,
        "is_default": rule is None,
        "can_edit": can_edit,
    }


class SchedulingRuleListView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(tags=["Resources"], summary="Setup time around bookings", responses=OpenApiTypes.OBJECT)
    def get(self, request):
        profile, scope = get_queue_scope(request.user)
        departments = Department.objects.all()
        if access.placements_enabled():
            acting_scope = access.scope_or_none(request.user)
            covered = []
            if acting_scope is not None:
                covered = sorted(
                    {
                        placement.department_id
                        for placement in acting_scope.placements
                        if placement.department_id is not None
                    }
                )
            if not (acting_scope is not None and acting_scope.is_organisation):
                departments = departments.filter(pk__in=covered)
        elif profile.role != ROLE_ADMINISTRATOR:
            departments = departments.filter(pk=profile.department_id)
        return Response(
            {
                "default_minutes": DEFAULT_BUFFER,
                "results": [
                    _rule_row(department, profile, scope)
                    for department in departments.order_by("name")
                ],
            }
        )


class SchedulingRuleView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="Change a department's setup time",
        request=RuleSerializer,
        responses=OpenApiTypes.OBJECT,
    )
    def patch(self, request, department_id):
        profile, scope = get_queue_scope(request.user)
        department = get_object_or_404(Department, pk=department_id)
        row = _rule_row(department, profile, scope)
        if not row["can_edit"]:
            raise PermissionDenied("Only an administrator or the department's head can change this.")
        serializer = RuleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        SchedulingRule.objects.update_or_create(
            department=department,
            defaults={**serializer.validated_data, "updated_by": request.user},
        )
        return Response(_rule_row(department, profile, scope))
