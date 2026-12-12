
import logging
from datetime import timedelta
from typing import ClassVar

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Count, ProtectedError, Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, serializers, status
from rest_framework.authentication import BasicAuthentication, SessionAuthentication
from rest_framework.decorators import (
    api_view,
    parser_classes,
    permission_classes,
    throttle_classes,
)
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.tiers import notify_new_ticket
from ismp.accounts import (
    create_ticket_notification,
    current_user,
    ensure_app_info,
    ensure_profile,
    forbidden_profile_changes,
    owned_tickets_query,
)
from ismp.audit import record_audit
from ismp.auto_assignment import auto_assign
from ismp.bff import sync_identity
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    _assignee_name,
    get_queue_scope,
    role_for,
)
from ismp.filevalidation import attachment_rules
from ismp.geocoding import reverse_geocode
from ismp.help_content import get_info_content
from ismp.idempotency import (
    IDEMPOTENCY_HEADER,
    REPLAY_HEADER,
    clean_key,
    replay_window_seconds,
    request_fingerprint,
)
from ismp.malware_scanning import MalwareScannerUnavailable
from ismp.models import (
    IncidentTitleOption,
    ServiceTitleOption,
    SsoSession,
)
from ismp.notifications import visible_queryset
from ismp.oidc_auth import (
    ConditionalGreenHillTokenAuthentication,
    ISMPAdminRequired,
    ISMPBearerRequired,
    ISMPStaffWriteRequired,
)
from ismp.outbreak import check_outbreak
from ismp.public_tracking import public_progress, public_title
from ismp.report_email import send_report_confirmation
from ismp.serializers import (
    IncidentTitleOptionAdminSerializer,
    IncidentTitleOptionSerializer,
    ServiceTitleOptionAdminSerializer,
    ServiceTitleOptionSerializer,
)
from ismp.services import (
    determine_priority_and_sla,
    generate_ticket_number,
    get_routing_destination,
    validate_category_subcategory,
)
from ismp.sla_clock import start_clock
from ismp.sla_display import requester_sla_fields
from ismp.throttles import GeocodeThrottle, PublicIncidentThrottle
from ismp.ticket_attachments import download_attachment_for_current_user
from ismp.ticket_closure_info import closure_fields
from ismp.ticket_state import get_state, get_state_label
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE

from .models import (
    Campus,
    Category,
    Department,
    DepartmentFaq,
    GeneralFaq,
    Incident,
    IncidentAttachment,
    Notification,
    PopularDepartment,
    RoutingRule,
    Service,
    ServiceCategory,
    ServiceRequest,
    ServiceRequestAttachment,
    ServiceSubcategory,
    SLATarget,
    Subcategory,
    TicketAuditEntry,
    UserSession,
)
from .serializers import (
    AppInfoSerializer,
    CampusSerializer,
    CategorySerializer,
    DepartmentFaqAdminSerializer,
    DepartmentSerializer,
    GeneralFaqSerializer,
    IncidentSerializer,
    NotificationSerializer,
    PasswordChangeSerializer,
    PopularDepartmentSerializer,
    PopularDepartmentWriteSerializer,
    RoutingRuleSerializer,
    ServiceCategorySerializer,
    ServiceRequestHistorySerializer,
    ServiceSerializer,
    ServiceSubcategorySerializer,
    SLATargetSerializer,
    SubcategorySerializer,
    TicketSerializer,
    UserProfileSerializer,
    UserProfileWriteSerializer,
    UserSessionSerializer,
    UserSettingsWriteSerializer,
)

'''
Department views that allow listing, creating, updating, and deleting departments.
These views are accessible to both admin users and the public, with appropriate permissions enforced for each action.
'''

logger = logging.getLogger(__name__)
class DepartmentListView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [ISMPAdminRequired()]

    @extend_schema(tags=["Departments"], responses=DepartmentSerializer(many=True))
    def get(self, request):
        departments = Department.objects.all()
        serializer = DepartmentSerializer(departments, many=True)
        return Response(serializer.data)

    parser_classes: ClassVar[list] = [MultiPartParser, FormParser, JSONParser]

    @extend_schema(
        tags=["Departments"],
        request=DepartmentSerializer,
        responses={201: DepartmentSerializer},
    )
    def post(self, request):
        serializer = DepartmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


'''
department detail view that allows retrieving, updating, and deleting a single department.
This view is accessible to both admin users and the public, with appropriate permissions enforced for each action
'''
class DepartmentDetailView(APIView):
    """A single department, including its presentation content."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [ISMPAdminRequired()]

    parser_classes: ClassVar[list] = [MultiPartParser, FormParser, JSONParser]

    @extend_schema(tags=["Departments"], responses=DepartmentSerializer)
    def get(self, request, pk):
        department = get_object_or_404(Department, pk=pk)
        serializer = DepartmentSerializer(department)
        return Response(serializer.data)

    @extend_schema(
        tags=["Departments"],
        request=DepartmentSerializer,
        responses=DepartmentSerializer,
    )
    def put(self, request, pk):
        department = get_object_or_404(Department, pk=pk)
        serializer = DepartmentSerializer(department, data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Departments"],
        request=DepartmentSerializer,
        responses=DepartmentSerializer,
    )
    def patch(self, request, pk):
        department = get_object_or_404(Department, pk=pk)
        serializer = DepartmentSerializer(
            department, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Departments"],
        request=None,
        responses={204: None, 404: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    def delete(self, request, pk):
        department = get_object_or_404(Department, pk=pk)
        try:
            department.delete()
        except ProtectedError:
            return Response(
                {"detail": "Department cannot be deleted because it is in use."},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

'''
service category views that allow listing, creating, updating, and deleting service categories.
'''
class ServiceCategoryListView(APIView):
    """The service catalogue's categories (used to group services)."""

    authentication_classes = [
        ConditionalGreenHillTokenAuthentication,
        BasicAuthentication,
        SessionAuthentication,
    ]

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        if self.request.method == "POST" and not settings.ISMP_AUTH_ENFORCED:
            return [AllowAny()]
        if self.request.method == "POST":
            return [ISMPAdminRequired()]
        return [ISMPAdminRequired()]

    @extend_schema(
        tags=["Services"], responses=ServiceCategorySerializer(many=True)
    )
    def get(self, request):
        categories = ServiceCategory.objects.all()
        search_query = request.query_params.get("search", "").strip()

        if search_query:
            categories = categories.filter(
                Q(name__icontains=search_query)
                | Q(description__icontains=search_query)
            )

        serializer = ServiceCategorySerializer(categories, many=True)
        return Response(serializer.data)

    @extend_schema(
        tags=["Services"],
        auth=[],
        request=ServiceCategorySerializer,
        responses={201: ServiceCategorySerializer},
    )
    def post(self, request):
        serializer = ServiceCategorySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

'''
service category detail view that allows retrieving, updating, and deleting a single service category.
This view is accessible to both admin users and the public, with appropriate permissions enforced for each action.
'''
class ServiceCategoryDetailView(APIView):
    authentication_classes = [
        ConditionalGreenHillTokenAuthentication,
        BasicAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Services"],
        request=ServiceCategorySerializer,
        responses=ServiceCategorySerializer,
    )
    def put(self, request, pk):
        category = get_object_or_404(ServiceCategory, pk=pk)
        serializer = ServiceCategorySerializer(category, data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Services"],
        request=ServiceCategorySerializer,
        responses=ServiceCategorySerializer,
    )
    def patch(self, request, pk):
        category = get_object_or_404(ServiceCategory, pk=pk)
        serializer = ServiceCategorySerializer(
            category, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Services"],
        request=None,
        responses={204: None, 404: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    def delete(self, request, pk):
        category = get_object_or_404(ServiceCategory, pk=pk)
        try:
            category.delete()
        except ProtectedError:
            return Response(
                {
                    "detail": (
                        "Service subcategory cannot be deleted because "
                        "it is in use."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class DepartmentImageView(APIView):
    """The picture on a department's card, served to anyone.

    It is read through the storage the site uses (disk or a bucket), so the
    bucket can stay private. The browser may keep it for a day: a new upload
    gets a new file name, which changes the address in `image_url`.
    """

    permission_classes = [AllowAny]
    authentication_classes: ClassVar[list] = []

    @extend_schema(tags=["Departments"], responses={200: OpenApiTypes.BINARY})
    def get(self, request, pk):
        department = get_object_or_404(Department, pk=pk)
        if not department.image:
            return Response(
                {"detail": "This department has no picture."},
                status=status.HTTP_404_NOT_FOUND,
            )
        extension = department.image.name.rsplit(".", 1)[-1].lower()
        content_type = {
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "png": "image/png",
            "gif": "image/gif",
            "webp": "image/webp",
        }.get(extension, "application/octet-stream")
        response = FileResponse(
            department.image.open("rb"), content_type=content_type
        )
        response["Cache-Control"] = "public, max-age=86400"
        response["X-Content-Type-Options"] = "nosniff"
        return response


class ServiceSubcategoryListView(APIView):
    """Subcategories of a service category: read by the request form, and
    added to by an administrator."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [ISMPAdminRequired()]

    @extend_schema(
        tags=["Services"],
        responses=ServiceSubcategorySerializer(many=True),
    )
    def get(self, request, category_id):
        subcategories = ServiceSubcategory.objects.filter(
            service_category_id=category_id
        )
        # The request form lists only subcategories that have a service to
        # ask for; an administrator can ask for all of them to manage them.
        show_all = (
            request.query_params.get("include_empty") == "true"
            and ISMPAdminRequired().has_permission(request, self)
        )
        if not show_all:
            in_use = Service.objects.filter(
                is_active=True, service_subcategory__isnull=False
            ).values("service_subcategory")
            subcategories = subcategories.filter(pk__in=in_use)
        return Response(
            ServiceSubcategorySerializer(
                subcategories.order_by("pk"), many=True
            ).data
        )

    @extend_schema(
        tags=["Services"],
        request=ServiceSubcategorySerializer,
        responses={201: ServiceSubcategorySerializer},
    )
    def post(self, request, category_id):
        get_object_or_404(ServiceCategory, pk=category_id)
        data = request.data.copy()
        data["service_category"] = category_id
        serializer = ServiceSubcategorySerializer(data=data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class ServiceSubcategoryDetailView(APIView):
    """Rename or remove one service subcategory (administrator only)."""

    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Services"],
        request=ServiceSubcategorySerializer,
        responses=ServiceSubcategorySerializer,
    )
    def patch(self, request, pk):
        subcategory = get_object_or_404(ServiceSubcategory, pk=pk)
        # A subcategory stays under the category it was made in.
        data = {
            key: value for key, value in request.data.items()
            if key != "service_category"
        }
        serializer = ServiceSubcategorySerializer(
            subcategory, data=data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Services"],
        request=None,
        responses={204: None, 404: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    def delete(self, request, pk):
        subcategory = get_object_or_404(ServiceSubcategory, pk=pk)
        try:
            subcategory.delete()
        except ProtectedError:
            return Response(
                {
                    "detail": (
                        "This subcategory has services or requests under it, "
                        "so it cannot be deleted."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)
'''
category views that allow listing, creating, updating, and deleting categories.
these views are accessible to both admin users and the public, with appropriate permissions enforced for each action.
'''
class CategoryListView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [ISMPAdminRequired()]

    @extend_schema(tags=["Categories"], responses=CategorySerializer(many=True))
    def get(self, request):
        categories = Category.objects.select_related("department").all()

# Filter categories based on search query and department ID if provided
        search_query = request.query_params.get("search", "").strip()
        department_id = request.query_params.get("department")


        if search_query:
            categories = categories.filter(name__icontains=search_query)

        if department_id:
            if not department_id.isdigit():
                return Response(
                    {"detail": "Department must be a valid ID."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            categories = categories.filter(department_id=int(department_id))

        serializer = CategorySerializer(categories, many=True)
        return Response(serializer.data)

    @extend_schema(
        tags=["Categories"],
        request=CategorySerializer,
        responses={201: CategorySerializer},
    )
    def post(self, request):
        serializer = CategorySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

'''
Category detail view that allows retrieving, updating, and deleting a single category.
'''
class CategoryDetailView(APIView):
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Categories"], request=CategorySerializer, responses=CategorySerializer
    )
    def put(self, request, pk):
        category = get_object_or_404(Category, pk=pk)
        serializer = CategorySerializer(category, data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Categories"], request=CategorySerializer, responses=CategorySerializer
    )
    def patch(self, request, pk):
        category = get_object_or_404(Category, pk=pk)
        serializer = CategorySerializer(
            category, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Categories"],
        request=None,
        responses={204: None, 404: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    def delete(self, request, pk):
        category = get_object_or_404(Category, pk=pk)
        try:
            category.delete()
        except ProtectedError:
            return Response(
                {"detail": "Category cannot be deleted because it is in use."},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

# subcategory views that allow listing, creating, updating, and deleting subcategories.
class SubcategoryListView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [ISMPAdminRequired()]

    @extend_schema(
        tags=["Incident Subcategories"],
        responses=SubcategorySerializer(many=True),
    )
    def get(self, request, category_id):
        subcategories = Subcategory.objects.filter(category_id=category_id)
        show_all = (
            request.query_params.get("include_inactive") == "true"
            and ISMPAdminRequired().has_permission(request, self)
        )
        if not show_all:
            subcategories = subcategories.filter(is_active=True)
        serializer = SubcategorySerializer(subcategories, many=True)
        return Response(serializer.data)

    @extend_schema(
        tags=["Incident Subcategories"],
        request=SubcategorySerializer,
        responses={201: SubcategorySerializer},
    )
    def post(self, request, category_id):
        get_object_or_404(Category, pk=category_id)
        data = request.data.copy()
        body_category_id = data.get("category")

        if body_category_id is not None and str(body_category_id) != str(category_id):
            return Response(
                {"category": ["Category must match the URL."]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data["category"] = category_id
        serializer = SubcategorySerializer(data=data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


# Subcategory detail view that allows retrieving, updating, and deleting a single subcategory.

class SubcategoryDetailView(APIView):
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Incident Subcategories"],
        request=SubcategorySerializer,
        responses=SubcategorySerializer,
    )
    def put(self, request, pk):
        subcategory = get_object_or_404(Subcategory, pk=pk)
        serializer = SubcategorySerializer(
            subcategory,
            data=request.data,
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Incident Subcategories"],
        request=SubcategorySerializer,
        responses=SubcategorySerializer,
    )
    def patch(self, request, pk):
        subcategory = get_object_or_404(Subcategory, pk=pk)
        serializer = SubcategorySerializer(
            subcategory,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Incident Subcategories"],
        request=None,
        responses={
            204: None,
            404: OpenApiTypes.OBJECT,
            409: OpenApiTypes.OBJECT,
        },
    )
    def delete(self, request, pk):
        subcategory = get_object_or_404(Subcategory, pk=pk)

        try:
            subcategory.delete()
        except ProtectedError:
            return Response(
                {
                    "detail": (
                        "Incident subcategory cannot be deleted "
                        "because it is in use."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        return Response(status=status.HTTP_204_NO_CONTENT)


# Campus list view that allows listing all campuses.
class CampusListView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["Campuses"],
        responses=CampusSerializer(many=True),
    )
    def get(self, request):
        campuses = Campus.objects.all().order_by("name")
        serializer = CampusSerializer(campuses, many=True)
        return Response(serializer.data)


class IncidentHistoryPagination(PageNumberPagination):
    """Pagination settings for incident and service-request history."""

    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100


class IncidentHistoryResponseSerializer(serializers.Serializer):
    """Response format for paginated incident history."""

    count = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = IncidentSerializer(many=True)


def sees_every_incident(user):
    """Administrators see every incident, not just their own.

    The ISMP role decides. A Django superuser only keeps the widening while
    sign-in enforcement is off, for local development.
    """

    if role_for(user) == ROLE_ADMINISTRATOR:
        return True
    return not settings.ISMP_AUTH_ENFORCED and user.is_superuser

def wants_everything(request):
    """Administrators can ask for every ticket with ?scope=all.

    Everyone else, and everyone who does not ask, gets only their own.
    """
    return (
        request.query_params.get("scope") == "all"
        and sees_every_incident(request.user)
    )

def _with_assignment(rows, tickets, viewer):
    """Add ``is_assigned`` and ``assigned_to_name`` to each serialized row.

    The history lists feed the My tickets page, which shows who is working on
    each ticket. The rule is the one the tracking payload already uses
    (``_assignment_fields``): the name appears only once an officer has accepted
    the ticket, and only for the requester or queue staff.
    """

    return [
        {**row, **_assignment_fields(ticket, viewer)}
        for row, ticket in zip(rows, tickets, strict=True)
    ]


class IncidentHistoryView(APIView):
    """Return the authenticated user's incident history."""

    permission_classes = (ISMPBearerRequired, IsAuthenticated)

    @extend_schema(
        tags=["Incidents"],
        responses=IncidentHistoryResponseSerializer,
    )
    def get(self, request):
        if wants_everything(request):
            incidents = Incident.objects.all()
        else:
            incidents = Incident.objects.filter(
                requester=request.user,
            )

        incidents = incidents.select_related(
            "category",
            "subcategory",
            "campus",
            "department",
            "school",
            "assigned_to__profile",
        ).prefetch_related(
            "attachments",
        ).order_by("-created_at", "-id")

        status_filter = request.query_params.get(
            "status", ""
        ).strip()

        if status_filter:
            valid_statuses = {
                choice[0]
                for choice in Incident._meta.get_field(
                    "status"
                ).choices
            }

            if status_filter not in valid_statuses:
                return Response(
                    {
                        "detail": (
                            "Invalid status. Choose from: "
                            f"{', '.join(sorted(valid_statuses))}."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            incidents = incidents.filter(status=status_filter)

        category_filter = request.query_params.get(
            "category", ""
        ).strip()

        if category_filter:
            if not category_filter.isdigit():
                return Response(
                    {
                        "detail": (
                            "Category must be a valid category ID."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if not Category.objects.filter(
                id=int(category_filter)
            ).exists():
                return Response(
                    {"detail": "Category not found."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            incidents = incidents.filter(
                category_id=int(category_filter),
            )

        paginator = IncidentHistoryPagination()
        page = paginator.paginate_queryset(
            incidents,
            request,
            view=self,
        )
        serializer = IncidentSerializer(page, many=True)
        return paginator.get_paginated_response(
            _with_assignment(serializer.data, page, request.user)
        )


class ServiceRequestHistoryView(APIView):
    """Return the authenticated user's service-request history."""

    permission_classes = (ISMPBearerRequired, IsAuthenticated)

    @extend_schema(
        tags=["Services"],
        responses={
            200: ServiceRequestHistorySerializer(many=True),
        },
    )
    def get(self, request):
        service_requests = ServiceRequest.objects.filter(
            ticket_type="SERVICE",
            deleted_at__isnull=True,
        )
        if not wants_everything(request):
            service_requests = service_requests.filter(
                requester=request.user,
            )
        service_requests = service_requests.select_related(
            "service",
            "campus",
            "assigned_to__profile",
        ).annotate(
            attachment_count=Count("attachments"),
        ).order_by("-createdAt", "-id")
        status_filter = request.query_params.get(
            "status", ""
        ).strip().upper()

        if status_filter:
            valid_statuses = {
                choice[0]
                for choice in ServiceRequest._meta.get_field(
                    "status"
                ).choices
            }

            if status_filter not in valid_statuses:
                return Response(
                    {
                        "detail": (
                            "Invalid status. Choose from: "
                            f"{', '.join(sorted(valid_statuses))}."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            service_requests = service_requests.filter(
                status=status_filter,
            )

        paginator = IncidentHistoryPagination()
        page = paginator.paginate_queryset(
            service_requests,
            request,
            view=self,
        )
        serializer = ServiceRequestHistorySerializer(
            page,
            many=True,
        )
        return paginator.get_paginated_response(
            _with_assignment(serializer.data, page, request.user)
        )
    
'''
Incident submission view. This view allows users to submit new incidents. 
It handles both authenticated and unauthenticated users, validates the submitted data, generates a unique ticket number, and creates a notification for the user.
'''
class IncidentSubmissionView(APIView):
    permission_classes: ClassVar[list] = [AllowAny]
    parser_classes: ClassVar[list] = [JSONParser, FormParser, MultiPartParser]
    throttle_classes: ClassVar[list] = []
    public_mode = False

    @extend_schema(
        tags=["Incidents"],
        request=IncidentSerializer,
        responses={201: IncidentSerializer},
    )
    def post(self, request):
        serializer = IncidentSerializer(
            data=request.data,
            context={"request": request, "public_mode": self.public_mode},
        )
        serializer.is_valid(raise_exception=True)
        subcategory = serializer.validated_data["subcategory"]

        # Derive category and department from the selected subcategory
        # when either value was not supplied.
        category = serializer.validated_data.get("category")
        if category is None:
            category = subcategory.category

        department = serializer.validated_data.get("department")
        if department is None:
            department = category.department

        if department is None:
            return Response(
                {
                    "detail": (
                        "The selected subcategory is not linked to a department."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if category.department_id != department.id:
            return Response(
                {
                    "detail": (
                        "Selected category does not belong "
                        "to the selected department."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not validate_category_subcategory(category, subcategory):
            return Response(
                {
                    "detail": (
                        "Selected subcategory does not "
                        "belong to the selected category."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        priority, sla = determine_priority_and_sla(subcategory)

        # Start the SLA clock in working time: the category's own target,
        # otherwise the default for the priority.
        sla_clock = start_clock(category.pk, priority, timezone.now())

        # Route the incident to the destination campus when a rule matches.
        # The responsible department remains the one selected above.
        source_campus = serializer.validated_data.get("campus")
        destination_campus = get_routing_destination(
            ticket_type="INCIDENT",
            campus=source_campus,
            category=category,
        )
        is_public = self.public_mode
        consent_given = serializer.validated_data.get("consent_given", False)
        incident = serializer.save(
            requester=(
                request.user if request.user.is_authenticated else None
            ),
            department=department,
            category=category,
            campus=destination_campus or source_campus,
            priority=priority,
            sla=sla,
            **sla_clock,
            unpicked_since=timezone.now(),
            ticket_number=generate_ticket_number(),
            source="public" if is_public else "portal",
            consent_at=timezone.now() if consent_given else None,
        )
        auto_assign(KIND_INCIDENT, incident)
        notify_new_ticket(KIND_INCIDENT, incident)
        try:
            check_outbreak(incident)
        except Exception:
            logger.exception("Outbreak rule failed for %s", incident.pk)

        # Create a notification for the incident reporter.
        notification_owner = (
            request.user if request.user.is_authenticated else None
        )
        if notification_owner is not None:
            create_ticket_notification(
                user=notification_owner,
                ticket_number=incident.ticket_number,
                title=incident.title,
                category_name=category.name,
            )

        data = IncidentSerializer(incident).data
        if is_public:
            data["email_sent"] = send_report_confirmation(incident)
        return Response(data, status=status.HTTP_201_CREATED)

    def get_permissions(self):
        if self.request.method == "GET":
            return [ISMPAdminRequired()]
        return [AllowAny()]

    @extend_schema(
        tags=["Incidents"],
        responses=IncidentSerializer(many=True),
    )
    def get(self, request):
        incidents = Incident.objects.select_related(
            "department",
            "category",
            "subcategory",
            "campus",
        ).order_by("-created_at")

        return Response(IncidentSerializer(incidents, many=True).data)

def _admin_wants_inactive(view):
    """An administrator can ask for hidden titles too, to manage them."""
    return (
        view.request.query_params.get("include_inactive") == "true"
        and ISMPAdminRequired().has_permission(view.request, view)
    )


@extend_schema(
    tags=["Incident Subcategories"],
    parameters=[
        OpenApiParameter(
            "subcategory",
            int,
            required=True,
            description="Id of the subcategory to list title options for.",
        )
    ],
    responses=IncidentTitleOptionSerializer(many=True),
)
class IncidentTitleOptionListView(generics.ListCreateAPIView):
    """Titles offered under an incident subcategory.

    Anyone may read them (the public report page needs them); only an
    administrator may add one.
    """

    pagination_class = None

    def get_serializer_class(self):
        if self.request.method == "GET" and not _admin_wants_inactive(self):
            return IncidentTitleOptionSerializer
        return IncidentTitleOptionAdminSerializer

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [ISMPAdminRequired()]

    def get_queryset(self):
        raw = self.request.query_params.get("subcategory")
        try:
            subcategory_id = int(raw)
        except (TypeError, ValueError):
            raise ValidationError(
                {"subcategory": "A numeric subcategory id is required."}
            )
        titles = IncidentTitleOption.objects.filter(subcategory_id=subcategory_id)
        if not _admin_wants_inactive(self):
            titles = titles.filter(is_active=True)
        return titles


@extend_schema(tags=["Incident Subcategories"])
class IncidentTitleOptionDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Rename, hide or remove one incident title (administrator only)."""

    serializer_class = IncidentTitleOptionAdminSerializer
    queryset = IncidentTitleOption.objects.all()
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]
    http_method_names: ClassVar[list] = ["get", "patch", "delete", "options"]

@extend_schema(
    tags=["Services"],
    parameters=[
        OpenApiParameter(
            "service",
            int,
            required=True,
            description="Id of the service to list title options for.",
        )
    ],
    responses=ServiceTitleOptionSerializer(many=True),
)
class ServiceTitleOptionListView(generics.ListCreateAPIView):
    """Titles offered under a service.

    Anyone may read them (the request page needs them); only an administrator
    may add one.
    """

    pagination_class = None

    def get_serializer_class(self):
        if self.request.method == "GET" and not _admin_wants_inactive(self):
            return ServiceTitleOptionSerializer
        return ServiceTitleOptionAdminSerializer

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [ISMPAdminRequired()]

    def get_queryset(self):
        raw = self.request.query_params.get("service")
        try:
            service_id = int(raw)
        except (TypeError, ValueError):
            raise ValidationError(
                {"service": "A numeric service id is required."}
            )
        titles = ServiceTitleOption.objects.filter(service_id=service_id)
        if not _admin_wants_inactive(self):
            titles = titles.filter(is_active=True)
        return titles


@extend_schema(tags=["Services"])
class ServiceTitleOptionDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Rename, hide or remove one service title (administrator only)."""

    serializer_class = ServiceTitleOptionAdminSerializer
    queryset = ServiceTitleOption.objects.all()
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]
    http_method_names: ClassVar[list] = ["get", "patch", "delete", "options"]


class PublicIncidentSubmissionView(IncidentSubmissionView):
    """Incident reports from people who are not signed in.

    Same form as the signed-in route, plus the public rules: consent,
    honeypot and rate limit.
    """

    public_mode = True
    throttle_classes: ClassVar[list] = [PublicIncidentThrottle]
    http_method_names: ClassVar[list] = ["post", "options"]

    def get_permissions(self):
        return [AllowAny()]

INCIDENT_PROGRESS = {
    "OPEN": "Your incident has been received and is awaiting action.",
    "IN_PROGRESS": "Your incident is being worked on by the service team.",
    "PENDING": "Your incident is pending further action or information.",
    "PENDING_PARTS": "Your incident is on hold while parts are being sourced.",
    "RESOLVED": "Your incident has been resolved.",
    "REOPENED": "Your incident was reopened and sent back to the service team.",
    "CLOSED": "Your incident has been closed.",
}

SERVICE_PROGRESS = {
    "SUBMITTED": "Your request has been received.",
    "PENDING_APPROVAL": "Your request is waiting for approval.",
    "OPEN": "Your request is open and awaiting action.",
    "IN_PROGRESS": "Your request is being worked on by the service team.",
    "PENDING_PARTS": "Your request is on hold while parts are being sourced.",
    "RESOLVED": "Your request has been fulfilled.",
    "REOPENED":"Your request was reopened and sent back to the service team.",
    "CLOSED": "Your request has been closed.",
}

DEFAULT_PROGRESS = "Please contact the service team for an update."

def _assignment_fields(ticket, viewer):
    """Assignment info for the tracking payload.

    Tracking needs no login, so ``is_assigned`` is public but the officer's
    name is only shown to the person who raised the ticket and to signed-in
    staff with queue access.
    """

    # A ticket that auto-assignment only tagged, and nobody has accepted, is
    # still open to any officer, so the requester sees it as not yet assigned.
    is_assigned = ticket.assigned_to_id is not None and not (
        ticket.auto_assigned and ticket.accepted_at is None
    )
    can_see_name = (
        viewer is not None
        and viewer.is_authenticated
        and (
            (
                ticket.requester_id is not None
                and ticket.requester_id == viewer.pk
            )
            or get_queue_scope(viewer) is not None
        )
    )
    return {
        "is_assigned": is_assigned,
        "assigned_to_name": (
            _assignee_name(ticket.assigned_to)
            if is_assigned and can_see_name
            else None
        ),
    }

def _viewer_sees_progress(incident, viewer):
    """The requester and queue staff get the full progress timeline.

    Same rule as the assignee name in ``_assignment_fields``: everyone else
    keeps getting exactly what the open route has always returned.
    """
    if viewer is None or not viewer.is_authenticated:
        return False
    if incident.requester_id is not None and incident.requester_id == viewer.pk:
        return True
    return get_queue_scope(viewer) is not None

def _track_incident(ticket_number, viewer = None):
    incident = (
        Incident.objects.select_related("department", "category", "campus", "assigned_to__profile")
        .filter(ticket_number=ticket_number)
        .first()
    )
    if incident is None:
        return None

    payload = {
        "kind": "incident",
        "ticket_number": incident.ticket_number,
        "title": incident.title,
        "status": incident.status,
        "state": get_state(incident.status),
        "state_label": get_state_label(incident.status),
        **_assignment_fields(incident, viewer),
        "progress_message": INCIDENT_PROGRESS.get(
            incident.status, DEFAULT_PROGRESS
        ),
        "priority": incident.priority,
        "sla": incident.sla,
        **requester_sla_fields(incident),
        **closure_fields(incident),
        "department_name": (
            incident.department.name if incident.department else None
        ),
        "category_name": incident.category.name,
        "campus_name": incident.campus.name,
        "last_updated": incident.updated_at,
    }

    if _viewer_sees_progress(incident, viewer):
        payload.update(public_progress(incident))
    return payload

def _track_service_request(ticket_number, viewer=None):
    # Binned requests and legacy incident-type rows are not trackable.
    service_request = (
        ServiceRequest.objects.select_related("department", "campus", "assigned_to__profile")
        .filter(
            ticketNumber=ticket_number,
            ticket_type="SERVICE",
            deleted_at__isnull=True,
        )
        .first()
    )
    if service_request is None:
        return None

    return {
        "kind": "service",
        "ticket_number": service_request.ticketNumber,
        "title": service_request.title or service_request.category,
        "status": service_request.status,
        "state": get_state(service_request.status),
        "state_label": get_state_label(service_request.status),
        **_assignment_fields(service_request, viewer),
        "progress_message": SERVICE_PROGRESS.get(
            service_request.status, DEFAULT_PROGRESS
        ),
        "priority": None,
        "sla": None,
        **requester_sla_fields(service_request),
        **closure_fields(service_request),
        "department_name": (
            service_request.department.name
            if service_request.department
            else None
        ),
        "category_name": service_request.category,
        "campus_name": (
            service_request.campus.name if service_request.campus else None
        ),
        "last_updated": service_request.updatedAt,
    }

def _public_safe(payload, ticket_number, viewer):
    """Narrow a publicly reported incident's answer for anyone but staff.

    The ticket number is all a visitor needs, so what they get back is
    only the progress and a shortened title; nothing staff typed leaves.
    """
    if payload.get("kind") != "incident":
        return payload
    incident = Incident.objects.filter(
        ticket_number=ticket_number, source="public"
    ).first()
    if incident is None:
        return payload
    if viewer.is_authenticated and get_queue_scope(viewer) is not None:
        return payload
    payload.update(public_progress(incident))
    payload["title"] = public_title(incident)
    return payload


@extend_schema(
    operation_id="track_ticket",
    tags=["Tickets"],
    responses={200: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def track_ticket(request, ticket_number):
    ticket_number = ticket_number.strip()
    prefix = ticket_number.upper()

    # The prefix says which table to search; an unrecognised prefix
    # (for example an old-format number) falls back to searching both.
    if prefix.startswith("INC-"):
        lookups = (_track_incident,)
    elif prefix.startswith("REQ-"):
        lookups = (_track_service_request,)
    else:
        lookups = (_track_incident, _track_service_request)

    for lookup in lookups:
        payload = lookup(ticket_number, request.user)
        if payload is not None:
            return Response(
                _public_safe(payload, ticket_number, request.user)
            )

    return Response(
        {"error": "Ticket not found"},
        status=status.HTTP_404_NOT_FOUND,
    )

'''
This view allows administrators to retrieve the details of a specific incident by its ticket number.
It includes related information such as department, category, subcategory, and campus.
'''
@extend_schema(
    tags=["Incidents"],
    responses=IncidentSerializer,
)
@api_view(["GET"])
@permission_classes([ISMPBearerRequired, ISMPAdminRequired])
def incident_details(request, ticket_number):
    try:
        incident = Incident.objects.select_related(
            "department", "category", "subcategory", "campus"
        ).get(ticket_number=ticket_number)
        return Response(IncidentSerializer(incident, context={"include_sla": True}).data
        )
    except Incident.DoesNotExist:
        return Response(
            {"error": "Incident not found"},
            status=status.HTTP_404_NOT_FOUND,
        )


'''
This view allows administrators to download an attachment associated with a specific incident.
It retrieves the attachment by its ID and returns it as a file response for download.
'''
@extend_schema(
    tags=["Incidents"],
    responses={200: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@permission_classes([ISMPBearerRequired, ISMPAdminRequired])
def download_incident_attachment(request, attachment_id):
    attachment = get_object_or_404(IncidentAttachment, pk=attachment_id)
    return download_attachment_for_current_user(request, attachment)


@extend_schema(
    tags=["Services"],
    responses={200: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@permission_classes([ISMPBearerRequired, ISMPAdminRequired])
def download_service_request_attachment(request, attachment_id):
    """Download a service-request attachment after checking current access."""
    attachment = get_object_or_404(ServiceRequestAttachment, pk=attachment_id)
    return download_attachment_for_current_user(request, attachment)

@extend_schema(
    tags=["Tickets"],
    operation_id="get_attachment_rules",
    summary="Accepted attachment file types and limits",
    description=(
        "Lists the file extensions, MIME types and limits accepted for "
        "incident and service request attachments. Use `accept` as the "
        "`accept` attribute of the file input. Rejected uploads return "
        "400 with the reason under `attachments`."
    ),
    responses={200: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def attachment_rules_view(request):
    """Return the file types and limits accepted for ticket attachments.

    Used by incident and service-request forms to restrict the file picker
    and to show users exactly which files the system accepts.
    """
    return Response(attachment_rules())


@extend_schema(
    tags=["Tickets"],
    summary="Name the place at a GPS reading",
    description=(
        "Returns `{\"place\": \"...\"}` using Google Maps, or `place: null` "
        "when it is not set up or cannot tell. Used by the public report form."
    ),
    responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
@permission_classes([AllowAny])
@throttle_classes([GeocodeThrottle])
def reverse_geocode_view(request):
    try:
        latitude = float(request.query_params.get("lat", ""))
        longitude = float(request.query_params.get("lng", ""))
    except ValueError:
        return Response(
            {"detail": "lat and lng must be numbers."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return Response(
            {"detail": "lat or lng is out of range."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    place = reverse_geocode(
        latitude, longitude, request.query_params.get("accuracy")
    )
    return Response({"place": place})

'''
This view allows users to list available services and create service tickets.
It supports filtering services by search query, category, and department.
'''
@extend_schema(
    tags=["Services"],
    methods=["GET"],
    operation_id="list_catalogue_services",
    responses=ServiceSerializer(many=True),
)
@extend_schema(
    tags=["Services"],
    methods=["POST"],
    operation_id="create_service_ticket",
    request=TicketSerializer,
    parameters=[
        OpenApiParameter(
            name=IDEMPOTENCY_HEADER,
            type=OpenApiTypes.STR,
            location=OpenApiParameter.HEADER,
            required=False,
            description=(
                "Optional client-generated key. Resending the same key "
                "returns the request created by the first attempt instead "
                "of creating a duplicate."
            ),
        ),
    ],
    responses={
        201: TicketSerializer,
        400: OpenApiTypes.OBJECT,
        503: OpenApiTypes.OBJECT,
    },
)
@api_view(["GET", "POST"])
@permission_classes([ISMPStaffWriteRequired])
@parser_classes([JSONParser, FormParser, MultiPartParser])
def create_service(request):
    """List the service catalogue, and submit a service request.

    ``POST`` is protected against retries in two ways. A client that sends an
    ``Idempotency-Key`` header gets the original request back when it resends
    the same key; a client that does not gets the original request back when
    it resends an identical payload within
    ``settings.SERVICE_REQUEST_IDEMPOTENCY_WINDOW`` seconds. A replayed
    response carries the ``Idempotent-Replay: true`` header so callers can
    tell the two apart.
    """
    if request.method == "GET":
        # A withdrawn service stays in the table so existing requests keep
        # resolving, but it must not be offered as a new request.
        services = Service.objects.select_related("category", "department")
        # An administrator can ask for hidden services too, to manage them.
        if not (
            request.query_params.get("include_inactive") == "true"
            and ISMPAdminRequired().has_permission(request, None)
        ):
            services = services.filter(is_active=True)

        search_query = request.query_params.get("search", "").strip()
        category_id = request.query_params.get("category")
        department_id = request.query_params.get("department")
        subcategory_id = request.query_params.get("subcategory")
        if subcategory_id:
            if not subcategory_id.isdigit():
                return Response(
                    {"detail": "Subcategory must be a valid ID."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            services = services.filter(service_subcategory_id=int(subcategory_id))

        if search_query:
            services = services.filter(
                Q(name__icontains=search_query)
                | Q(description__icontains=search_query)
                | Q(department__name__icontains=search_query)
            )

        if category_id:
            if not category_id.isdigit():
                return Response(
                    {"detail": "Category must be a valid ID."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            services = services.filter(category_id=int(category_id))

        if department_id:
            if not department_id.isdigit():
                return Response(
                    {"detail": "Department must be a valid ID."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            services = services.filter(department_id=int(department_id))

        return Response(ServiceSerializer(services, many=True).data)

    user = current_user(request)
    idempotency_key = clean_key(request.headers.get(IDEMPOTENCY_HEADER))
    fingerprint = request_fingerprint(request, user)

    existing = _find_previous_submission(idempotency_key, fingerprint)
    if existing is not None:
        return _replayed_response(existing)

    serializer = TicketSerializer(
        data=request.data,
        context={"ticket_type": "SERVICE", "acting_user": user},
    )
    serializer.is_valid(raise_exception=True)

    source_campus = serializer.validated_data.get("campus")
    destination_campus = get_routing_destination(
        ticket_type="SERVICE",
        campus=source_campus,
    )

    try:
        ticket = serializer.save(
            ticket_type="SERVICE",
            requester=user,
            campus=destination_campus or source_campus,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint,
        )
        
    except MalwareScannerUnavailable:
        return Response(
            {
                "detail": (
                    "File scanning is temporarily unavailable. "
                    "Please try again later."
                )
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    except IntegrityError:
        # A concurrent retry slipped past the lookup above and hit the unique
        # idempotency key (or, vanishingly rarely, a ticket number) constraint.
        existing = _find_previous_submission(idempotency_key, fingerprint)
        if existing is not None:
            return _replayed_response(existing)

        logger.exception("Service request submission hit an integrity error")
        return Response(
            {
                "detail": (
                    "The request could not be saved. Please try again."
                )
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    except DatabaseError:
        logger.exception("Service request submission hit a database error")
        return Response(
            {
                "detail": (
                    "The request could not be saved. Please try again."
                )
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    auto_assign(KIND_SERVICE, ticket)
    notify_new_ticket(KIND_SERVICE, ticket)
    create_ticket_notification(
        user=user,
        ticket_number=ticket.ticketNumber,
        title=ticket.title or ticket.category or "Service request",
        category_name=ticket.category or "Service desk",
    )

    return Response(
        TicketSerializer(ticket).data,
        status=status.HTTP_201_CREATED,
    )


def _find_previous_submission(idempotency_key, fingerprint):
    """Return the request an identical submission already created, if any.

    A matching idempotency key always wins, however old it is: the client is
    asserting that this really is a retry. Without a key, only requests made
    inside the replay window count, so a user can still submit genuinely
    identical requests later on.
    """
    if idempotency_key:
        existing = ServiceRequest.objects.filter(
            idempotency_key=idempotency_key
        ).first()

        if existing is not None:
            return existing

    window_start = timezone.now() - timedelta(
        seconds=replay_window_seconds()
    )

    return (
        ServiceRequest.objects.filter(
            request_fingerprint=fingerprint,
            deleted_at__isnull=True,
            createdAt__gte=window_start,
        )
        .order_by("createdAt")
        .first()
    )


def _replayed_response(ticket):
    """Return a previously created request, flagged as a replayed response."""
    response = Response(
        TicketSerializer(ticket).data,
        status=status.HTTP_201_CREATED,
    )
    response[REPLAY_HEADER] = "true"
    return response


@extend_schema(
    operation_id="get_service_request_details",
    tags=["Services"],
    responses={
        200: TicketSerializer,
        404: OpenApiTypes.OBJECT,
    },
)

# This view allows users to retrieve the details of a specific service request by its ticket number, ensuring that the request belongs to the acting user.
# It checks if the ticket exists and is of type "SERVICE" and returns the serialized ticket data if found, or a 404 error if not found.
@api_view(["GET"])
def service_request_details(request, ticket_number):
    user = current_user(request)
    ensure_profile(user)

    try:
        ticket = ServiceRequest.objects.select_related("service").filter(
            owned_tickets_query(request, user),
            ticket_type="SERVICE",
            deleted_at__isnull=True,
        ).get(ticketNumber=ticket_number)
    except ServiceRequest.DoesNotExist:
        return Response(
            {"detail": "Service request not found."},
            status=status.HTTP_404_NOT_FOUND,
        )

    return Response(TicketSerializer(ticket).data)


@extend_schema(
    tags=["Services"],
    operation_id="get_my_service_request_details",
    responses={
        200: TicketSerializer,
        404: OpenApiTypes.OBJECT,
    },
)
@api_view(["GET"])
@permission_classes([ISMPBearerRequired, IsAuthenticated])
def service_request_history_details(request, ticket_number):
    """Retrieve one service request owned by the authenticated user."""

    tickets = ServiceRequest.objects.select_related(
        "service",
        "campus",
        "assigned_to__profile",
    ).filter(
        ticketNumber=ticket_number,
        ticket_type="SERVICE",
        deleted_at__isnull=True,
    )
    if not sees_every_incident(request.user):
        tickets = tickets.filter(requester=request.user)

    try:
        ticket = tickets.get()
    except ServiceRequest.DoesNotExist:
        return Response(
            {"detail": "Service request not found."},
            status=status.HTTP_404_NOT_FOUND,
        )

    # Who is handling it, so the requester's ticket page can say so. The same
    # rule as the tracking page: the name goes to the requester and queue staff.
    return Response({**TicketSerializer(ticket).data, **_assignment_fields(ticket, request.user)})


@extend_schema(
    tags=["FAQs"],
    operation_id="get_help_info",
    responses={200: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
def help_info(request, key):
    """Return one help/information entry by its content key."""
    content = get_info_content(key)
    if content is None:
        return Response(
            {"detail": "Help content not found."},
            status=status.HTTP_404_NOT_FOUND,
        )
    return Response(content)


@extend_schema(
    tags=["FAQs"],
    operation_id="list_help_content",
    responses={200: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
def help_content_list(request):
    """Return every help/information entry keyed by its content key."""
    return Response(get_info_content())


# This view allows users to retrieve a list of FAQs for all departments, keyed by department name. 
# The frontend can use this single payload to resolve a department's FAQs, allowing the FAQ content to be maintained in the backend.
@extend_schema(
    tags=["FAQs"],
    operation_id="list_department_faqs",
    responses={200: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def department_faqs(request):
    """Return all active department FAQs keyed by department name."""
    rows = DepartmentFaq.objects.filter(is_active=True).select_related(
        "department"
    )
    data = {}
    for faq in rows:
        data.setdefault(faq.department.name, []).append(
            {"question": faq.question, "answer": faq.answer}
        )
    return Response(data)


# This view allows users to retrieve their profile information, including account facts, and update their profile settings.
class ProfileView(APIView):
    """The signed-in user's profile together with their account facts."""

    @extend_schema(tags=["Profile"], responses=UserProfileSerializer)
    def get(self, request):
        user = current_user(request)
        profile = ensure_profile(user)
        # The profile page is where a person checks the name and photo ISMP
        # shows, so it is the one read that must not serve a stale copy: a
        # session that has not asked Auth for five minutes asks now.
        session = request.auth
        if isinstance(session, SsoSession) and sync_identity(session):
            profile.refresh_from_db()
        return Response(UserProfileSerializer(profile).data)

    @extend_schema(
        tags=["Profile"],
        request=UserProfileWriteSerializer,
        responses=UserProfileSerializer,
    )
    def patch(self, request):
        user = current_user(request)
        profile = ensure_profile(user)
        serializer = UserProfileWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        blocked = forbidden_profile_changes(profile, data)
        if blocked:
            return Response(blocked, status=status.HTTP_403_FORBIDDEN)

        user_fields = []
        if "username" in data and data["username"] != user.get_username():
            username = data["username"].strip()
            if (
                get_user_model()
                .objects.filter(username=username)
                .exclude(pk=user.pk)
                .exists()
            ):
                return Response(
                    {"username": ["That username is already taken."]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            user.username = username
            user_fields.append("username")

        if "email" in data and data["email"] != user.email:
            user.email = data["email"]
            user_fields.append("email")

        if user_fields:
            user.save(update_fields=user_fields)

        profile_fields = [
            "full_name", "phone", "role", "bio", "avatar", "campus", "department"
        ]
        update_fields = []
        for field in profile_fields:
            if field in data:
                setattr(profile, field, data[field])
                update_fields.append(field)

        if update_fields:
            profile.save(update_fields=update_fields)

        return Response(UserProfileSerializer(profile).data)

'''
this view allows users to manage their profile settings, 
including notification preferences, security settings, and appearance options.
'''
class ProfileSettingsView(APIView):

    @extend_schema(tags=["Settings"], responses=UserProfileSerializer)
    def get(self, request):
        user = current_user(request)
        profile = ensure_profile(user)
        return Response(UserProfileSerializer(profile).data)

    @extend_schema(
        tags=["Settings"],
        request=UserProfileSerializer,
        responses=UserProfileSerializer,
    )
    def patch(self, request):
        user = current_user(request)
        profile = ensure_profile(user)
        editable = {
            "two_factor": "two_factor",
            "login_alerts": "login_alerts",
            "notify_ticket_updates": "notify_ticket_updates",
            "notify_reminders": "notify_reminders",
            "notify_announcements": "notify_announcements",
            "notify_email_digest": "notify_email_digest",
            "reduce_motion": "reduce_motion",
            "theme": "theme",
            "is_away": "is_away",
            "away_until": "away_until",
        }
        serializer = UserSettingsWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        update_fields = []
        for key, value in serializer.validated_data.items():
            field = editable.get(key)
            if field and getattr(profile, field) != value:
                setattr(profile, field, value)
                update_fields.append(field)
        # Nobody sets a return date without being away.
        if "is_away" in update_fields and not profile.is_away:
            profile.away_until = None
            update_fields.append("away_until")
        if update_fields:
            profile.save(update_fields=update_fields)
        return Response(UserProfileSerializer(profile).data)

'''
This view allows users to view the devices they are currently signed in on,
providing a list of active sessions associated with their account.
'''
class ProfileSessionListView(APIView):

    @extend_schema(tags=["Profile"], responses=UserSessionSerializer(many=True))
    def get(self, request):
        user = current_user(request)
        ensure_profile(user)
        sessions = UserSession.objects.filter(user=user)
        return Response(UserSessionSerializer(sessions, many=True).data)


'''
This view allows users to revoke a specific session, effectively signing out of that device.
The user's own device cannot be revoked to prevent accidental lockouts.
'''
class ProfileSessionRevokeView(APIView):

    @extend_schema(tags=["Profile"], request=None, responses={204: None})
    def delete(self, request, pk):
        user = current_user(request)
        session = get_object_or_404(UserSession, pk=pk, user=user)
        if session.is_current:
            return Response(
                {"detail": "You cannot sign out of this device."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        session.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


'''
This view allows users to change their account password by providing the current password and a new password.
It validates the current password and updates the user's password if valid, also recording the time of the password change in the user's profile.
'''
class ProfilePasswordView(APIView):

    @extend_schema(
        tags=["Profile"],
        request=PasswordChangeSerializer,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        user = current_user(request)
        profile = ensure_profile(user)
        serializer = PasswordChangeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        current_password = serializer.validated_data["current_password"]
        new_password = serializer.validated_data["new_password"]

        if user.has_usable_password() and not user.check_password(current_password):
            return Response(
                {"current_password": ["That password is not correct."]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save(update_fields=["password"])
        profile.password_changed_at = timezone.now()
        profile.save(update_fields=["password_changed_at"])
        return Response(
            {
                "detail": "Password updated.",
                "password_changed_at": profile.password_changed_at,
            }
        )

'''
This view allows users to retrieve their notifications, including both 
personal notifications and broadcast notifications.

A notification names a ticket, so it is authorized under the acting context as
well as under the account: see ``ismp.notifications``. A response that nought
about a ticket the current scope cannot open is worse than a missing one.
'''
class NotificationListView(APIView):

    @extend_schema(
        tags=["Notifications"],
        responses=NotificationSerializer(many=True),
    )
    def get(self, request):
        user = current_user(request)
        ensure_profile(user)
        notifications = Notification.objects.filter(Q(user=user) | Q(user__isnull=True))
        notifications = visible_queryset(user, notifications)
        return Response(NotificationSerializer(notifications, many=True).data)

    @extend_schema(tags=["Notifications"], request=None, responses={204: None})
    def delete(self, request):
        user = current_user(request)
        Notification.objects.filter(user=user).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


'''
This view allows users to mark a specific notification as read,
updating its read status in the database and returning the updated notification data.
'''
class NotificationReadView(APIView):

    @extend_schema(
        tags=["Notifications"],
        request=None,
        responses=NotificationSerializer,
    )
    def post(self, request, pk):
        user = current_user(request)
        # A notification the acting context may not see must be a 404 here too,
        # otherwise marking it read would confirm that it exists.
        visible = visible_queryset(
            user, Notification.objects.filter(Q(user=user) | Q(user__isnull=True))
        )
        notification = get_object_or_404(visible, pk=pk)
        if not notification.read:
            notification.read = True
            notification.save(update_fields=["read"])
        return Response(NotificationSerializer(notification).data)


'''
This view allows users to mark all their notifications as read,
updating the read status of all notifications in the database and returning the count of updated notifications.
'''
class NotificationReadAllView(APIView):

    @extend_schema(
        tags=["Notifications"],
        request=None,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        user = current_user(request)
        visible = visible_queryset(user, Notification.objects.filter(user=user))
        updated = visible.filter(read=False).update(read=True)
        return Response({"updated": updated})


'''
This view allows users to clear all their notifications,
deleting all notifications associated with the user from the database and returning a 204 No Content response
'''
class NotificationClearView(APIView):

    @extend_schema(tags=["Notifications"], request=None, responses={204: None})
    def post(self, request):
        user = current_user(request)
        visible = visible_queryset(user, Notification.objects.filter(user=user))
        visible.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

'''
This view allows users to retrieve application information, including version, 
build number, and other relevant details.
'''
class AppInfoView(APIView):
    # Read by the public report page before sign-in.
    permission_classes = [AllowAny]

    @extend_schema(tags=["Settings"], responses=AppInfoSerializer)
    def get(self, request):
        return Response(AppInfoSerializer(ensure_app_info()).data)


'''
This view allows users to retrieve a list of general FAQs that are not tied to any specific department.
It provides information on common questions and answers that are relevant to all users.
'''
class GeneralFaqListView(APIView):

    @extend_schema(
        tags=["FAQs"],
        responses=GeneralFaqSerializer(many=True),
    )
    def get(self, request):
        faqs = GeneralFaq.objects.all()
        return Response(GeneralFaqSerializer(faqs, many=True).data)

@extend_schema(tags=["FAQs"])
class DepartmentFaqAdminListCreateView(generics.ListCreateAPIView):
    """Admins list (all, including inactive) and add department FAQs."""

    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]
    serializer_class = DepartmentFaqAdminSerializer

    def get_queryset(self):
        queryset = DepartmentFaq.objects.select_related("department")
        department = self.request.query_params.get("department")
        if department:
            queryset = queryset.filter(department_id=department)
        return queryset


@extend_schema(tags=["FAQs"])
class DepartmentFaqAdminDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Admins edit a FAQ. DELETE only deactivates it, so nothing is lost."""

    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]
    serializer_class = DepartmentFaqAdminSerializer
    queryset = DepartmentFaq.objects.select_related("department")

    def perform_destroy(self, instance):
        instance.is_active = False
        instance.save(update_fields=["is_active", "updated_at"])

'''
This view allows users to retrieve a list of popular departments that are highlighted in the "Popular Category" row.
It provides information on departments that are frequently accessed or requested by users.
'''
class PopularDepartmentListView(APIView):

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [ISMPAdminRequired()]

    @extend_schema(
        tags=["Departments"],
        responses=PopularDepartmentSerializer(many=True),
    )
    def get(self, request):
        popular = PopularDepartment.objects.select_related("department")
        return Response(PopularDepartmentSerializer(popular, many=True).data)

    @extend_schema(
        tags=["Departments"],
        request=PopularDepartmentWriteSerializer,
        responses={201: PopularDepartmentSerializer},
    )
    def post(self, request):
        serializer = PopularDepartmentWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        popular_department = serializer.save()
        return Response(
            PopularDepartmentSerializer(popular_department).data,
            status=status.HTTP_201_CREATED,
        )

class DepartmentSubcategoryListView(APIView):
    """Every subcategory that belongs to a department."""

    # The public report form needs the chosen department's subcategories.
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["Incident Subcategories"],
        responses=SubcategorySerializer(many=True),
    )
    def get(self, request, pk):
        subcategories = (
            Subcategory.objects.select_related("category", "category__department")
            .filter(category__department_id=pk)
            .order_by("category__name", "name")
            .filter(category__department_id=pk, is_active=True)
        )
        return Response(SubcategorySerializer(subcategories, many=True).data)


'''
This view allows users to retrieve a list of tickets that have been moved to the bin.
Users can view these tickets and have the option to restore them from the bin.
'''
class BinTicketListView(APIView):

    @extend_schema(tags=["Tickets"], responses={200: OpenApiTypes.OBJECT})
    def get(self, request):
        user = current_user(request)
        ensure_profile(user)
        incidents = Incident.objects.select_related(
            "department", "category", "subcategory", "campus"
        ).filter(owned_tickets_query(request, user), deleted_at__isnull=False)
        service_tickets = ServiceRequest.objects.select_related("service").filter(
            owned_tickets_query(request, user), deleted_at__isnull=False
        )
        items = [serialize_bin_incident(item) for item in incidents] + [
            serialize_bin_ticket(item) for item in service_tickets
        ]
        items.sort(key=lambda item: item["deletedAt"] or "", reverse=True)
        return Response({"count": len(items), "results": items})

'''
This view allows users to move a ticket to the bin or restore it from the bin.
Users can perform actions on tickets by specifying the ticket number and the desired action (delete or restore).
'''
class TicketBinActionView(APIView):

    """Move a ticket to the bin, or restore it from the bin."""
    @extend_schema(
        tags=["Tickets"],
        request=None,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request, ticket_number, action):
        if action not in {"delete", "restore"}:
            return Response(
                {"detail": "Unsupported action."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = current_user(request)
        ensure_profile(user)
        
        owned = owned_tickets_query(request, user)
        incident = Incident.objects.filter(
            owned, ticket_number=ticket_number
        ).first()

        ticket = ServiceRequest.objects.filter(
            owned, ticketNumber=ticket_number
        ).first()

        if incident is None and ticket is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        target = incident if incident is not None else ticket
        kind = "incident" if incident is not None else "service"
        was_deleted = target.deleted_at is not None
        target.deleted_at = timezone.now() if action == "delete" else None
        state_changed = (action == "delete") != was_deleted
        with transaction.atomic():
            target.save(update_fields=["deleted_at"])
            if state_changed:
                record_audit(
                    kind,
                    target,
                    user,
                    (
                        TicketAuditEntry.ACTION_TICKET_DELETED
                        if action == "delete"
                        else TicketAuditEntry.ACTION_TICKET_RESTORED
                    ),
                    field="deleted_at",
                    old_value="in bin" if was_deleted else "active",
                    new_value="active" if was_deleted else "in bin",
                )
        if incident is not None:
            payload = serialize_bin_incident(incident)
        else:
            payload = serialize_bin_ticket(ticket)
        return Response(payload)

'''
This view allows users to retrieve a list of every live (not binned) ticket they have raised, including both incidents and service tickets.
Users can choose to include binned tickets in the response by providing a query parameter.
'''
class MyTicketListView(APIView):

    @extend_schema(tags=["Tickets"], responses={200: OpenApiTypes.OBJECT})
    def get(self, request):
        user = current_user(request)
        ensure_profile(user)
        include_binned = request.query_params.get("bin") in {"1", "true"}
        incidents = Incident.objects.select_related(
            "department", "category", "subcategory", "campus"
        ).filter(owned_tickets_query(request, user)).annotate(
            attachment_count=Count("attachments", distinct=True)
        )
        service_tickets = ServiceRequest.objects.select_related("service").filter(
            owned_tickets_query(request, user)
        ).annotate(attachment_count=Count("attachments", distinct=True))
        if not include_binned:
            incidents = incidents.filter(deleted_at__isnull=True)
            service_tickets = service_tickets.filter(deleted_at__isnull=True)
        items = [serialize_bin_incident(item) for item in incidents] + [
            serialize_bin_ticket(item) for item in service_tickets
        ]
        items.sort(key=lambda item: item["createdAt"] or "", reverse=True)
        return Response({"count": len(items), "results": items})


'''
This function serializes an incident for inclusion in the bin or ticket list.
'''
def serialize_bin_incident(incident):

    """Shared shape for incidents in the ticket list and the bin."""

    return {
        "id": incident.ticket_number,
        **requester_sla_fields(incident),
        **closure_fields(incident),
        "kind": "incident",
        "categoryId": str(incident.department_id or incident.category_id or ""),
        "categoryName": incident.category.name if incident.category_id else "",
        "title": incident.title,
        "subcategory": incident.subcategory.name if incident.subcategory_id else "",
        "location": incident.location,
        "description": incident.description,
        "campus": incident.campus.name if incident.campus_id else "",
        "status": incident.status,
        "createdAt": incident.created_at,
        "deletedAt": incident.deleted_at,
        "attachment_count": attachment_total(incident),
    }

'''
This function serializes a service ticket for inclusion in the bin or ticket list.
It provides a consistent shape for service tickets, including relevant details such as ticket number, category,
'''
def serialize_bin_ticket(ticket):
    return {
        "id": ticket.ticketNumber,
        **requester_sla_fields(ticket),
        **closure_fields(ticket),
        "kind": "service",
        "categoryId": str(ticket.service.department_id) if ticket.service_id else "",
        "categoryName": ticket.category,
        "title": ticket.category,
        "subcategory":ticket.service.name if ticket.service_id else ticket.service_other,
        "location": "",
        "description": ticket.description,
        "campus": "",
        "status": ticket.status,
        "createdAt": ticket.createdAt,
        "deletedAt": ticket.deleted_at,
        "attachment_count": attachment_total(ticket),
    }


def attachment_total(record):
    """Return the attachment count, using the query's count if present."""
    counted = getattr(record, "attachment_count", None)
    if counted is not None:
        return counted
    return record.attachments.count()


class ServiceDetailView(APIView):
    """Read a catalogue service (public); edit it (admin only)."""

    authentication_classes = [
        ConditionalGreenHillTokenAuthentication,
        BasicAuthentication,
        SessionAuthentication,
    ]

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [ISMPAdminRequired()]

    def _get_service(self, pk):
        return get_object_or_404(
            Service.objects.select_related("category", "department"),
            pk=pk,
        )

    @extend_schema(
        tags=["Services"],
        operation_id="get_service_details",
        responses={200: ServiceSerializer, 404: OpenApiTypes.OBJECT},
    )
    def get(self, request, pk):
        """Return details and form fields for one catalogue service."""
        return Response(ServiceSerializer(self._get_service(pk)).data)

    @extend_schema(
        tags=["Services"],
        request=ServiceSerializer,
        responses={200: ServiceSerializer, 404: OpenApiTypes.OBJECT},
    )
    def put(self, request, pk):
        service = self._get_service(pk)
        serializer = ServiceSerializer(service, data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Services"],
        request=ServiceSerializer,
        responses={200: ServiceSerializer, 404: OpenApiTypes.OBJECT},
    )
    def patch(self, request, pk):
        service = self._get_service(pk)
        serializer = ServiceSerializer(
            service, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class DepartmentServiceCreateView(APIView):
    """Add a catalogue service under a department (admin only)."""

    authentication_classes = [
        ConditionalGreenHillTokenAuthentication,
        BasicAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Services"],
        request=ServiceSerializer,
        responses={
            201: ServiceSerializer,
            400: OpenApiTypes.OBJECT,
            404: OpenApiTypes.OBJECT,
        },
    )
    def post(self, request, pk):
        department = get_object_or_404(Department, pk=pk)
        data = request.data.copy()
        data["department"] = department.pk
        serializer = ServiceSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class RoutingRuleListView(APIView):
    """List and create routing rules (admin only)."""

    authentication_classes = [
        ConditionalGreenHillTokenAuthentication,
        BasicAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["Routing Rules"],
        responses={200: RoutingRuleSerializer(many=True)},
    )
    def get(self, request):
        rules = RoutingRule.objects.select_related(
            "category", "campus", "destination_campus"
        ).all()
        serializer = RoutingRuleSerializer(rules, many=True)
        return Response(serializer.data)

    @extend_schema(
        tags=["Routing Rules"],
        request=RoutingRuleSerializer,
        responses={201: RoutingRuleSerializer, 400: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        serializer = RoutingRuleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class RoutingRuleDetailView(APIView):
    """Retrieve, update, or delete a routing rule (admin only)."""

    authentication_classes = [
        ConditionalGreenHillTokenAuthentication,
        BasicAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    def _get_rule(self, pk):
        return get_object_or_404(
            RoutingRule.objects.select_related(
                "category", "campus", "destination_campus"
            ),
            pk=pk,
        )

    @extend_schema(
        tags=["Routing Rules"],
        responses={200: RoutingRuleSerializer, 404: OpenApiTypes.OBJECT},
    )
    def get(self, request, pk):
        serializer = RoutingRuleSerializer(self._get_rule(pk))
        return Response(serializer.data)

    @extend_schema(
        tags=["Routing Rules"],
        request=RoutingRuleSerializer,
        responses={200: RoutingRuleSerializer, 400: OpenApiTypes.OBJECT},
    )
    def put(self, request, pk):
        serializer = RoutingRuleSerializer(
            self._get_rule(pk), data=request.data
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Routing Rules"],
        request=RoutingRuleSerializer,
        responses={200: RoutingRuleSerializer, 400: OpenApiTypes.OBJECT},
    )
    def patch(self, request, pk):
        serializer = RoutingRuleSerializer(
            self._get_rule(pk), data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Routing Rules"],
        responses={204: None, 404: OpenApiTypes.OBJECT},
    )
    def delete(self, request, pk):
        self._get_rule(pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class SLATargetListView(APIView):
    """List and create incident SLA targets (admin only)."""

    authentication_classes = [
        ConditionalGreenHillTokenAuthentication,
        BasicAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    @extend_schema(
        tags=["SLA Targets"],
        responses={200: SLATargetSerializer(many=True)},
    )
    def get(self, request):
        targets = SLATarget.objects.select_related("category").all()
        serializer = SLATargetSerializer(targets, many=True)
        return Response(serializer.data)

    @extend_schema(
        tags=["SLA Targets"],
        request=SLATargetSerializer,
        responses={201: SLATargetSerializer, 400: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        serializer = SLATargetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class SLATargetDetailView(APIView):
    """Retrieve, update, or delete an incident SLA target (admin only)."""

    authentication_classes = [
        ConditionalGreenHillTokenAuthentication,
        BasicAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]

    def _get_target(self, pk):
        return get_object_or_404(
            SLATarget.objects.select_related("category"),
            pk=pk,
        )

    @extend_schema(
        tags=["SLA Targets"],
        responses={200: SLATargetSerializer, 404: OpenApiTypes.OBJECT},
    )
    def get(self, request, pk):
        return Response(SLATargetSerializer(self._get_target(pk)).data)

    @extend_schema(
        tags=["SLA Targets"],
        request=SLATargetSerializer,
        responses={200: SLATargetSerializer, 400: OpenApiTypes.OBJECT},
    )
    def put(self, request, pk):
        serializer = SLATargetSerializer(
            self._get_target(pk), data=request.data
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["SLA Targets"],
        request=SLATargetSerializer,
        responses={200: SLATargetSerializer, 400: OpenApiTypes.OBJECT},
    )
    def patch(self, request, pk):
        serializer = SLATargetSerializer(
            self._get_target(pk), data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["SLA Targets"],
        responses={204: None, 404: OpenApiTypes.OBJECT},
    )
    def delete(self, request, pk):
        self._get_target(pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
