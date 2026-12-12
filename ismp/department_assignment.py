"""Department-level auto-assignment configuration."""

from django.conf import settings
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_SUPERVISOR,
    get_queue_scope,
)
from ismp.models import Department, UserProfile
from ismp.oidc_auth import ISMPBearerRequired
from ismp.serializers import DepartmentAssignmentMethodSerializer


class CanConfigureDepartmentAssignment(BasePermission):
    """Administrators anywhere; a Supervisor or Head only for their own department.

    A Department Supervisor still needs the campus and department scope the
    endpoint has always required, because they own one campus. A Department
    Head owns the whole department, so the department alone is enough.

    While sign-in is enforced the ISMP role decides and Django's ``is_staff``
    and ``is_superuser`` flags grant nothing; with enforcement off they still do,
    for local development.
    """

    message = "You cannot configure assignment for this department."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not ISMPBearerRequired().has_permission(request, view):
            return False

        if not settings.ISMP_AUTH_ENFORCED and (
            user.is_staff or user.is_superuser
        ):
            return True

        if access.placements_enabled():
            return _may_configure_under_context(request, view)

        try:
            profile = user.profile
        except UserProfile.DoesNotExist:
            return False

        if profile.role == ROLE_ADMINISTRATOR:
            return True
        if profile.role not in (ROLE_SUPERVISOR, ROLE_DEPARTMENT_HEAD):
            return False

        scoped = get_queue_scope(user)
        if scoped is None:
            return False
        if profile.department_id != view.kwargs["pk"]:
            return False
        if profile.role == ROLE_DEPARTMENT_HEAD:
            return True

        return profile.campus_id is not None


def _may_configure_under_context(request, view):
    """The same rule, answered from the acting role's placements.

    Two questions, in this order: may this role configure assignment at all,
    and do their placements reach the department in the URL? Being *allowed* to
    configure a department is not the same as being able to see it -- an Action
    Officer placed there still may not -- so the role is checked first.
    """

    try:
        department_id = int(view.kwargs["pk"])
    except (KeyError, TypeError, ValueError):
        return False

    scope = access.scope_or_none(request.user)
    if scope is None:
        return False
    if scope.role_label not in (
        ROLE_ADMINISTRATOR,
        ROLE_SUPERVISOR,
        ROLE_DEPARTMENT_HEAD,
    ):
        return False
    return scope.allow(department_id=department_id)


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
