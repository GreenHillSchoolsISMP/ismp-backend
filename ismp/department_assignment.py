"""Department-level auto-assignment configuration."""

from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_SUPERVISOR,
    get_queue_scope,
)
from ismp.models import Department, UserProfile
from ismp.oidc_auth import ISMPBearerRequired
from ismp.serializers import DepartmentAssignmentMethodSerializer


class CanConfigureDepartmentAssignment(BasePermission):
    message = "You cannot configure assignment for this department."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not ISMPBearerRequired().has_permission(request, view):
            return False

        if user.is_staff or user.is_superuser:
            return True

        try:
            profile = user.profile
        except UserProfile.DoesNotExist:
            return False

        if profile.role == ROLE_ADMINISTRATOR:
            return True
        if profile.role != ROLE_SUPERVISOR:
            return False

        scoped = get_queue_scope(user)
        return bool(
            scoped
            and profile.campus_id is not None
            and profile.department_id == view.kwargs["pk"]
        )


class DepartmentAssignmentMethodView(APIView):
    permission_classes = [CanConfigureDepartmentAssignment]

    @extend_schema(
        tags=["Departments"],
        responses=DepartmentAssignmentMethodSerializer,
    )
    def get(self, request, pk):
        department = get_object_or_404(Department, pk=pk)
        return Response(
            {
                "department_id": department.pk,
                "department_name": department.name,
                "assignment_method": department.assignment_method,
            }
        )

    @extend_schema(
        tags=["Departments"],
        request=DepartmentAssignmentMethodSerializer,
        responses={
            200: DepartmentAssignmentMethodSerializer,
            400: OpenApiResponse(description="Invalid assignment method."),
            403: OpenApiResponse(description="Not authorized for this department."),
            404: OpenApiTypes.OBJECT,
        },
    )
    def patch(self, request, pk):
        department = get_object_or_404(Department, pk=pk)
        serializer = DepartmentAssignmentMethodSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        department.assignment_method = serializer.validated_data[
            "assignment_method"
        ]
        department.save(update_fields=["assignment_method"])
        return Response(
            {
                "department_id": department.pk,
                "department_name": department.name,
                "assignment_method": department.assignment_method,
            },
            status=status.HTTP_200_OK,
        )
