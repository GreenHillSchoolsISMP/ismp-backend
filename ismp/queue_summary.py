"""Ticket counts per display state for the campus queue.

GET /technician/queue/summary/ returns how many tickets are Open, In Progress,
Resolved and Closed inside the signed-in user's queue scope. It uses the same
scope and the same ``assigned`` filter as the queue, so the numbers always
match the list the user sees.
"""

from django.db.models import Count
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
    get_queue_scope,
)
from ismp.models import Incident, ServiceRequest
from ismp.ticket_state import STATE_LABELS, STATE_ORDER, get_state


def count_by_state(scope, params):
    """Return ``{state: count}`` for incidents and service requests in scope."""

    totals = {state: 0 for state in STATE_ORDER}
    querysets = (
        Incident.objects.filter(deleted_at__isnull=True, **scope),
        ServiceRequest.objects.filter(
            ticket_type="SERVICE", deleted_at__isnull=True, **scope
        ),
    )
    for queryset in querysets:
        queryset = _apply_assignment(queryset, params)
        rows = queryset.order_by().values("status").annotate(total=Count("pk"))
        for row in rows:
            state = get_state(row["status"])
            if state is not None:
                totals[state] += row["total"]
    return totals


QueueSummarySerializer = inline_serializer(
    name="QueueStateSummary",
    fields={
        "total": serializers.IntegerField(),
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


class QueueSummaryView(APIView):
    permission_classes = [CanViewCampusQueue]

    @extend_schema(
        tags=["Tickets"],
        summary="Ticket counts per state for the campus queue",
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
            "user": request.user,
        }
        totals = count_by_state(scope, params)
        return Response(
            {
                "total": sum(totals.values()),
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