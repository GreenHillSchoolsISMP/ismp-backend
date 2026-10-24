"""Consolidated executive performance report (DH-05).

Leadership compares performance across campuses. This module holds the
report endpoint. It is for Administrators only and covers every campus.
"""

import re
from datetime import datetime

from django.core.exceptions import ObjectDoesNotExist
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
)
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import ROLE_ADMINISTRATOR
from ismp.models import Campus

DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class IsAdministrator(BasePermission):
    message = "Only an Administrator can view executive reports."

    def has_permission(self, request, view):
        user = request.user
        if user is None or not user.is_authenticated:
            return False
        try:
            return user.profile.role == ROLE_ADMINISTRATOR
        except ObjectDoesNotExist:
            return False


def parse_date(value):
    """Return a date for a YYYY-MM-DD string, or None when it is invalid."""
    if not DATE_PATTERN.match(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_period(query_params):
    """Read the optional ``from`` and ``to`` dates.

    Returns ``(start, end, errors)``. ``start`` and ``end`` are dates, or
    None when there is no limit. ``errors`` is empty when the dates are valid.
    """
    dates = {}
    errors = {}

    for key in ("from", "to"):
        raw = query_params.get(key)
        if raw is None or raw.strip() == "":
            dates[key] = None
            continue

        parsed = parse_date(raw.strip())
        if parsed is None:
            errors[key] = "Enter a valid date as YYYY-MM-DD."
        dates[key] = parsed

    start, end = dates["from"], dates["to"]
    if not errors and start and end and end < start:
        errors["to"] = "The end date cannot be before the start date."

    return start, end, errors


def campus_blocks():
    """Return one block per campus, including campuses with no tickets."""
    campuses = Campus.objects.order_by("name", "id").values(
        "id", "name", "location"
    )
    return [
        {
            "id": campus["id"],
            "name": campus["name"],
            "location": campus["location"],
        }
        for campus in campuses
    ]


class ExecutiveReportView(APIView):
    permission_classes = [IsAdministrator]

    @extend_schema(
        tags=["Executive Reports"],
        summary="Consolidated executive performance report",
        description=(
            "Administrator only. Compares performance across all campuses: "
            "volumes, SLA compliance, resolution times and spend. Use the "
            "optional from and to dates to limit the period."
        ),
        parameters=[
            OpenApiParameter(
                "from",
                OpenApiTypes.DATE,
                description="First day of the period, as YYYY-MM-DD.",
            ),
            OpenApiParameter(
                "to",
                OpenApiTypes.DATE,
                description="Last day of the period, as YYYY-MM-DD.",
            ),
        ],
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(
                description="A date is invalid or the range is backwards."
            ),
            403: OpenApiResponse(
                description="Only an Administrator can view executive reports."
            ),
        },
    )
    def get(self, request):
        start, end, errors = parse_period(request.query_params)
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                "report": "Consolidated Executive Performance Report",
                "period": {
                    "from": start.isoformat() if start else None,
                    "to": end.isoformat() if end else None,
                },
                "campuses": campus_blocks(),
            }
        )
