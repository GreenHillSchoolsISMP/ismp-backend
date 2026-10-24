"""Consolidated executive performance report (DH-05).

Leadership compares performance across campuses. This module holds the
report endpoint. It is for Administrators only and covers every campus.
"""

from django.core.exceptions import ObjectDoesNotExist
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import ROLE_ADMINISTRATOR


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


class ExecutiveReportView(APIView):
    permission_classes = [IsAdministrator]

    @extend_schema(
        tags=["Executive Reports"],
        summary="Consolidated executive performance report",
        description=(
            "Administrator only. Compares performance across all campuses: "
            "volumes, SLA compliance, resolution times and spend."
        ),
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(
                description="Only an Administrator can view executive reports."
            ),
        },
    )
    def get(self, request):
        return Response(
            {
                "report": "Consolidated Executive Performance Report",
                "campuses": [],
            }
        )
