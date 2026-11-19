"""Ticket counts per display state for the campus queue.

GET /technician/queue/summary/ returns how many tickets are Open, In Progress,
Resolved and Closed inside the signed-in user's queue scope. It uses the same
scope and the same ``assigned`` filter as the queue, so the numbers always
match the list the user sees.

It also returns ``suggested_for_me``: how many tickets are waiting for the
signed-in officer to pick up. This is the number for a "Suggested for you"
badge, and it matches the ``count`` of ``/technician/queue/?suggested=me``.
"""

from django.db.models import Count
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    inline_serializer,
)
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import (
    CanViewCampusQueue,
    _apply_assignment,
    _parse_assigned,
    _parse_kind,
    get_queue_scope,
)
from ismp.models import Incident, ServiceRequest
from ismp.oidc_auth import ISMPBearerRequired
from ismp.sla_clock import STOPPING_STATUSES
from ismp.sla_config import load_calendar
from ismp.sla_display import sla_display_fields
from ismp.ticket_state import STATE_LABELS, STATE_ORDER, get_state


def _scoped_querysets(scope, kind=None):
    """Incidents and service requests inside the signed-in user's scope.

    ``kind`` ("INCIDENT" or "SERVICE") keeps only that kind of ticket.
    """

    incidents = Incident.objects.filter(deleted_at__isnull=True, **scope)
    requests = ServiceRequest.objects.filter(
        ticket_type="SERVICE", deleted_at__isnull=True, **scope
    )
    if kind == "SERVICE":
        incidents = incidents.none()
    if kind == "INCIDENT":
        requests = requests.none()
    return incidents, requests

def count_by_state(scope, params):
    """Return ``{state: count}`` for incidents and service requests in scope."""

    totals = {state: 0 for state in STATE_ORDER}
    for queryset in _scoped_querysets(scope, params.get("kind")):
        queryset = _apply_assignment(queryset, params)
        rows = queryset.order_by().values("status").annotate(total=Count("pk"))
        for row in rows:
            state = get_state(row["status"])
            if state is not None:
                totals[state] += row["total"]
    return totals


def count_suggested_for_me(scope, params):
    """How many tickets in scope are suggested for the signed-in user."""

    total = 0
    for queryset in _scoped_querysets(scope):
        queryset = _apply_assignment(queryset, params)
        total += queryset.filter(
            suggested_resolvers__resolver=params["user"]
        ).count()
    return total


QueueSummarySerializer = inline_serializer(
    name="QueueStateSummary",
    fields={
        "total": serializers.IntegerField(),
        "suggested_for_me": serializers.IntegerField(),
        "sla_breached": serializers.IntegerField(),
        "sla_at_risk": serializers.IntegerField(),
        "resolved_today": serializers.IntegerField(),
        "states": inline_serializer(
            name="QueueStateCount",
            many=True,
            fields={
                "state": serializers.ChoiceField(
                    choices=list(STATE_ORDER)
                ),
                "label": serializers.CharField(),
                "count": serializers.IntegerField(),
            },
        ),
    },
)

AT_RISK_PERCENT = 75
def count_sla_health(scope, params, now=None):
    """``(breached, at_risk)`` among open incidents whose SLA clock runs."""

    now = now or timezone.now()
    calendar = load_calendar()
    incidents = _apply_assignment(
        Incident.objects.filter(
            deleted_at__isnull=True,
            sla_due_at__isnull=False,
            **scope,
        ).exclude(status__in=STOPPING_STATUSES),
        params,
    )

    breached = at_risk = 0
    for incident in incidents:
        fields = sla_display_fields(incident, now, calendar)
        if fields["sla_clock"] != "running":
            continue
        remaining = fields["sla_remaining_minutes"]
        percent = fields["sla_percent_elapsed"]
        if remaining is not None and remaining < 0:
            breached += 1
        elif percent is not None and percent >= AT_RISK_PERCENT:
            at_risk += 1
    return breached, at_risk


def count_resolved_today(scope, params, now=None):
    """Tickets resolved since midnight (local time) and still resolved."""

    now = now or timezone.now()
    start = timezone.localtime(now).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    total = 0
    for queryset in _scoped_querysets(scope):
        queryset = _apply_assignment(queryset, params)
        total += queryset.filter(
            resolved_at__gte=start,
            status__in=("RESOLVED", "CLOSED"),
        ).count()
    return total

class QueueSummaryView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewCampusQueue]

    @extend_schema(
        tags=["Tickets"],
        summary="Ticket counts per state for the campus queue",
        description=(
            "Also returns suggested_for_me, the number of tickets waiting "
            "for the signed-in officer to pick up, for a badge."
        ),
        parameters=[
            OpenApiParameter(
                "assigned",
                OpenApiTypes.STR,
                description=(
                    "me counts only tickets assigned to the signed-in user; "
                    "unassigned counts tickets nobody has claimed."
                ),
            ),
        ],
        responses={
            200: QueueSummarySerializer,
            403: OpenApiResponse(
                description="No access to a campus department queue."
            ),
        },
    )
    def get(self, request):
        _, scope = get_queue_scope(request.user)
        params = {
            "assigned": _parse_assigned(request.query_params),
            "kind": _parse_kind(request.query_params),
            "user": request.user,
        }
        totals = count_by_state(scope, params)
        breached, at_risk = count_sla_health(scope, params)
        return Response(
            {
                "total": sum(totals.values()),
                "suggested_for_me": count_suggested_for_me(scope, params),
                "sla_breached": breached,
                "sla_at_risk": at_risk,
                "resolved_today": count_resolved_today(scope, params),
                "states": [
                    {
                        "state": state,
                        "label": STATE_LABELS[state],
                        "count": totals[state],
                    }
                    for state in STATE_ORDER
                ],
            }
        )