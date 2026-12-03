"""Is the thing a requester is asking for free at the time they want it?

A request that books something for a time (a bus, a lab, a hall) names the
item and gives a start and an end. This answers, before the request is sent:

* ``free``    - nothing confirmed gets in the way.
* ``waiting`` - it is free, but other requests for it are still waiting for an
  answer. This is only a warning: whoever is approved first gets it.
* ``taken``   - confirmed bookings (setup time included) hold it. The request
  is refused, with when it is booked and when it is next free.

Only confirmed bookings block. A request nobody has approved yet does not hold
anything, so a declined or abandoned one never keeps a bus off the calendar.
The same check runs again when the request is sent, so two people filling in
the form at once cannot both get through.
"""

from datetime import timedelta

from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.models import Campus, Department, Resource, ResourceAllocation, Service, ServiceRequest
from ismp.oidc_auth import ISMPBearerRequired
from ismp.resource_allocation import (
    HOLDING,
    VENUE_KEYS,
    clashing_allocations,
    effective_buffers,
    free_units,
    is_borrowed,
    requested_window,
    suggest_resource,
    windows_clash,
)

STATUS_FREE = "free"
STATUS_WAITING = "waiting"
STATUS_TAKEN = "taken"

# How many later moments to try when looking for the next free time.
_MAX_CANDIDATES = 40


def _pretty(moment):
    """A moment as people read it: ``Dec 4, 2026, 6:00 AM`` in local time."""
    local = timezone.localtime(moment)
    return f"{local:%b} {local.day}, {local:%Y}, {local.hour % 12 or 12}:{local:%M} {local:%p}"


def _venue_key(details):
    for key in VENUE_KEYS:
        if key in details:
            return key
    return None


def _next_free(resource, start, end):
    """The earliest start, after the clash, from which the same length of time is free."""
    length = end - start
    before, _ = effective_buffers(resource)
    candidates = set()
    for allocation in ResourceAllocation.objects.filter(resource=resource, status__in=HOLDING):
        if allocation.ends_at is None:
            return None  # held with no end: there is no next free time to offer
        if allocation.ends_at > start:
            gap = max(allocation.buffer_after_minutes, before)
            candidates.add(allocation.ends_at + timedelta(minutes=gap))
    for candidate in sorted(candidates)[:_MAX_CANDIDATES]:
        if free_units(resource, candidate, candidate + length) >= 1:
            return candidate
    return None


def waiting_requests(resource, department, campus, start, end, exclude_pk=None):
    """The requests nobody has answered yet that are after this item at this time."""
    before, after = effective_buffers(resource)
    mine = (start, end, before, after)
    stock = list(
        Resource.objects.filter(department=department, campus=campus, is_active=True, is_bookable=True)
    )
    waiting = ServiceRequest.objects.filter(
        department=department,
        campus=campus,
        approved_at__isnull=True,
        declined_at__isnull=True,
        deleted_at__isnull=True,
    ).exclude(status__in=("CLOSED", "RESOLVED"))
    if exclude_pk is not None:
        waiting = waiting.exclude(pk=exclude_pk)
    found = []
    for other in waiting.exclude(service_details={}).only("pk", "title", "ticketNumber", "service_details"):
        other_start, other_end = requested_window(other)
        if other_start is None or other_end is None or is_borrowed(other):
            continue
        if suggest_resource(other, stock) != resource:
            continue
        if windows_clash(mine, (other_start, other_end, before, after)):
            found.append(other)
    return found


def check_availability(department, campus, details, title="", exclude_pk=None):
    """Say whether what the request asks for is free. Never raises for a request
    that simply is not a booking: those come back with ``checked`` false."""
    answer = {"checked": False, "status": STATUS_FREE}
    if department is None or campus is None or not isinstance(details, dict):
        return answer
    probe = ServiceRequest(title=title or "", service_details=details, department=department, campus=campus)
    if is_borrowed(probe):
        return answer  # lent by the piece: stock is checked when it is approved
    start, end = requested_window(probe)
    if start is None or end is None or end <= start:
        return answer
    stock = list(
        Resource.objects.filter(department=department, campus=campus, is_active=True, is_bookable=True)
    )
    resource = suggest_resource(probe, stock)
    if resource is None:
        return answer

    answer.update(checked=True, resource=resource.name, field=_venue_key(details))
    if free_units(resource, start, end) >= 1:
        waiting = len(waiting_requests(resource, department, campus, start, end, exclude_pk))
        if waiting:
            answer.update(
                status=STATUS_WAITING,
                waiting=waiting,
                message=(
                    f"{waiting} other request{'s are' if waiting != 1 else ' is'} waiting for "
                    f"{resource.name} around those times. It is first approved, first served, "
                    "so yours may not be confirmed. You can still send it."
                ),
            )
        return answer

    clashes = clashing_allocations(resource, start, end)
    booked_from = min((a.starts_at for a in clashes), default=start)
    ends = [a.ends_at for a in clashes]
    booked_until = None if None in ends or not ends else max(ends)
    next_free = _next_free(resource, start, end)

    span = f"from {_pretty(booked_from)}" + (f" to {_pretty(booked_until)}" if booked_until else " with no end time")
    message = f"{resource.name} is already booked {span}."
    message += (
        f" It is next free from {_pretty(next_free)}. Please choose another time or option."
        if next_free
        else " Please choose another time or option."
    )
    answer.update(
        status=STATUS_TAKEN,
        message=message,
        booked_from=booked_from,
        booked_until=booked_until,
        next_free=next_free,
    )
    return answer


class AvailabilityInputSerializer(serializers.Serializer):
    service = serializers.PrimaryKeyRelatedField(queryset=Service.objects.all(), required=False, allow_null=True)
    department = serializers.PrimaryKeyRelatedField(queryset=Department.objects.all(), required=False, allow_null=True)
    campus = serializers.PrimaryKeyRelatedField(queryset=Campus.objects.all())
    title = serializers.CharField(required=False, allow_blank=True, default="")
    details = serializers.DictField(required=False, default=dict)


class AvailabilityView(APIView):
    """Ask whether the item and times on a request form are free."""

    permission_classes = [ISMPBearerRequired]

    @extend_schema(
        tags=["Resources"],
        summary="Is what a request form asks to book free at those times?",
        request=AvailabilityInputSerializer,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        serializer = AvailabilityInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        service = data.get("service")
        department = service.department if service is not None else data.get("department")
        result = check_availability(department, data["campus"], data.get("details") or {}, data.get("title", ""))
        return Response(result, status=status.HTTP_200_OK)
