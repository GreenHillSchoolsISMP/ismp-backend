
import logging
from datetime import timedelta
from typing import ClassVar

from django.contrib.auth import get_user_model
from django.db import DatabaseError, IntegrityError
from django.db.models import ProtectedError, Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.authentication import BasicAuthentication, SessionAuthentication
from rest_framework.decorators import (
    api_view,
    parser_classes,
    permission_classes,
)
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.accounts import (
    create_ticket_notification,
    current_user,
    ensure_app_info,
    ensure_profile,
    get_default_user,
    owned_tickets_query,
)
from ismp.help_content import get_department_faqs, get_info_content
from ismp.idempotency import (
    IDEMPOTENCY_HEADER,
    REPLAY_HEADER,
    clean_key,
    replay_window_seconds,
    request_fingerprint,
)
from ismp.malware_scanning import MalwareScannerUnavailable
from ismp.services import (
    determine_priority_and_sla,
    generate_ticket_number,
    validate_category_subcategory,
)

from .models import (
    Campus,
    Category,
    Department,
    GeneralFaq,
    Incident,
    IncidentAttachment,
    Notification,
    PopularDepartment,
    Service,
    ServiceCategory,
    ServiceRequestAttachment,
    ServiceSubcategory,
    Subcategory,
    Ticket,
    UserSession,
)
from .serializers import (
    AppInfoSerializer,
    CampusSerializer,
    CategorySerializer,
    DepartmentSerializer,
    GeneralFaqSerializer,
    IncidentSerializer,
    NotificationSerializer,
    PasswordChangeSerializer,
    PopularDepartmentSerializer,
    PopularDepartmentWriteSerializer,
    ServiceCategorySerializer,
    ServiceRequestHistorySerializer,
    ServiceSubcategorySerializer,
    ServiceSerializer,
    SubcategorySerializer,
    TicketSerializer,
    UserProfileSerializer,
    UserProfileWriteSerializer,
    UserSessionSerializer,
    UserSettingsWriteSerializer,
)

logger = logging.getLogger(__name__)


class DepartmentListView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [IsAdminUser()]

    @extend_schema(tags=["Departments"], responses=DepartmentSerializer(many=True))
    def get(self, request):
        departments = Department.objects.all()
        serializer = DepartmentSerializer(departments, many=True)
        return Response(serializer.data)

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


class DepartmentDetailView(APIView):
    """A single department, including its presentation content."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [IsAdminUser()]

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


class ServiceCategoryListView(APIView):
    """The service catalogue's categories (used to group services)."""

    authentication_classes = [BasicAuthentication, SessionAuthentication]

    def get_permissions(self):
        if self.request.method in {"GET", "POST"}:
            return [AllowAny()]
        return [IsAdminUser()]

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


class ServiceCategoryDetailView(APIView):
    authentication_classes = [BasicAuthentication, SessionAuthentication]
    permission_classes = [IsAdminUser]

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


class CategoryListView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [IsAdminUser()]

    @extend_schema(tags=["Categories"], responses=CategorySerializer(many=True))
    def get(self, request):
        categories = Category.objects.select_related("department").all()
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


class CategoryDetailView(APIView):
    permission_classes = [IsAdminUser]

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


class SubcategoryListView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [IsAdminUser()]

    @extend_schema(
        tags=["Incident Subcategories"],
        responses=SubcategorySerializer(many=True),
    )
    def get(self, request, category_id):
        subcategories = Subcategory.objects.filter(category_id=category_id)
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


class ServiceSubcategoryListView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [IsAdminUser()]

    @extend_schema(
        tags=["Service Subcategories"],
        responses=ServiceSubcategorySerializer(many=True),
    )
    def get(self, request, category_id):
        subcategories = ServiceSubcategory.objects.filter(
            category_id=category_id
        ).select_related("category", "category__department")
        serializer = ServiceSubcategorySerializer(subcategories, many=True)
        return Response(serializer.data)

    @extend_schema(
        tags=["Service Subcategories"],
        request=ServiceSubcategorySerializer,
        responses={201: ServiceSubcategorySerializer},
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
        serializer = ServiceSubcategorySerializer(data=data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class ServiceSubcategoryDetailView(APIView):
    permission_classes = [IsAdminUser]

    @extend_schema(
        tags=["Service Subcategories"],
        request=ServiceSubcategorySerializer,
        responses=ServiceSubcategorySerializer,
    )
    def put(self, request, pk):
        subcategory = get_object_or_404(ServiceSubcategory, pk=pk)
        serializer = ServiceSubcategorySerializer(
            subcategory, data=request.data
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Service Subcategories"],
        request=ServiceSubcategorySerializer,
        responses=ServiceSubcategorySerializer,
    )
    def patch(self, request, pk):
        subcategory = get_object_or_404(ServiceSubcategory, pk=pk)
        serializer = ServiceSubcategorySerializer(
            subcategory, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Service Subcategories"],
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
                        "Service subcategory cannot be deleted because "
                        "it is in use."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class SubcategoryDetailView(APIView):
    permission_classes = [IsAdminUser]

    @extend_schema(
        tags=["Incident Subcategories"],
        request=SubcategorySerializer,
        responses=SubcategorySerializer,
    )
    def put(self, request, pk):
        subcategory = get_object_or_404(Subcategory, pk=pk)
        serializer = SubcategorySerializer(subcategory, data=request.data)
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
            subcategory, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @extend_schema(
        tags=["Incident Subcategories"],
        request=None,
        responses={204: None, 404: OpenApiTypes.OBJECT, 409: OpenApiTypes.OBJECT},
    )
    def delete(self, request, pk):
        subcategory = get_object_or_404(Subcategory, pk=pk)
        try:
            subcategory.delete()
        except ProtectedError:
            return Response(
                {
                    "detail": (
                        "Incident subcategory cannot be deleted because "
                        "it is in use."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class CampusListView(APIView):
    @extend_schema(tags=["Campuses"], responses=CampusSerializer(many=True))
    def get(self, request):
        campuses = Campus.objects.all().order_by("name")
        serializer = CampusSerializer(campuses, many=True)
        return Response(serializer.data)


class IncidentHistoryPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100


class IncidentHistoryResponseSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = IncidentSerializer(many=True)


class IncidentHistoryView(APIView):
    permission_classes = (IsAuthenticated,)

    @extend_schema(
        tags=["Incidents"],
        responses=IncidentHistoryResponseSerializer,
    )
    def get(self, request):
        if request.user.is_superuser:
            incidents = Incident.objects.all()
        else:
            incidents = Incident.objects.filter(requester=request.user)

        incidents = incidents.select_related(
            "category", "subcategory", "campus"
        ).order_by("-created_at", "-id")

        status_filter = request.query_params.get("status", "").strip()
        if status_filter:
            valid_statuses = {
                choice[0]
                for choice in Incident._meta.get_field("status").choices
            }
            if status_filter not in valid_statuses:
                return Response(
                    {
                        "detail": (
                            f"Invalid status. Choose from: "
                            f"{', '.join(sorted(valid_statuses))}."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            incidents = incidents.filter(status=status_filter)

        category_filter = request.query_params.get("category", "").strip()
        if category_filter:
            if not category_filter.isdigit():
                return Response(
                    {"detail": "Category must be a valid category ID."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not Category.objects.filter(id=int(category_filter)).exists():
                return Response(
                    {"detail": "Category not found."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            incidents = incidents.filter(category_id=int(category_filter))

        paginator = IncidentHistoryPagination()
        page = paginator.paginate_queryset(incidents, request, view=self)
        serializer = IncidentSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class ServiceRequestHistoryView(APIView):
    """List the authenticated user's service requests."""

    permission_classes = (IsAuthenticated,)

    @extend_schema(
        tags=["Services"],
        responses={200: ServiceRequestHistorySerializer(many=True)},
    )
    def get(self, request):
        service_requests = Ticket.objects.filter(
            requester=request.user,
            ticket_type="SERVICE",
            deleted_at__isnull=True,
        ).select_related(
            "service",
            "campus",
        ).order_by("-createdAt", "-id")

        status_filter = request.query_params.get(
            "status", ""
        ).strip().upper()

        if status_filter:
            valid_statuses = {
                choice[0]
                for choice in Ticket._meta.get_field(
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
                status=status_filter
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
        return paginator.get_paginated_response(serializer.data)

class IncidentSubmissionView(APIView):
    permission_classes: ClassVar[list] = [AllowAny]
    parser_classes: ClassVar[list] = [JSONParser, FormParser, MultiPartParser]

    @extend_schema(
        tags=["Incidents"],
        request=IncidentSerializer,
        responses={201: IncidentSerializer},
    )
    def post(self, request):
        serializer = IncidentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        subcategory = serializer.validated_data["subcategory"]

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
        incident = serializer.save(
            requester=request.user if request.user.is_authenticated else None,
            department=department,
            category=category,
            priority=priority,
            sla=sla,
            ticket_number=generate_ticket_number(),
        )

        notification_owner = (
            request.user if request.user.is_authenticated else get_default_user()
        )
        create_ticket_notification(
            user=notification_owner,
            ticket_number=incident.ticket_number,
            title=incident.title,
            category_name=category.name,
        )

        return Response(
            IncidentSerializer(incident).data,
            status=status.HTTP_201_CREATED,
        )

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAdminUser()]
        return [AllowAny()]

    @extend_schema(
        tags=["Incidents"],
        responses=IncidentSerializer(many=True),
    )
    def get(self, request):
        incidents = Incident.objects.select_related(
            "department", "category", "subcategory", "campus"
        ).order_by("-created_at")
        return Response(IncidentSerializer(incidents, many=True).data)


@extend_schema(
    operation_id="track_ticket",
    tags=["Tickets"],
    responses={200: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
def track_ticket(request, ticket_number):
    try:
        incident = Incident.objects.select_related(
            "department", "category", "campus"
        ).get(ticket_number=ticket_number)

        progress_messages = {
            "OPEN": "Your incident has been received and is awaiting action.",
            "IN_PROGRESS": "Your incident is being worked on by the service team.",
            "PENDING": "Your incident is pending further action or information.",
            "RESOLVED": "Your incident has been resolved.",
            "CLOSED": "Your incident has been closed.",
        }

        return Response(
            {
                "ticket_number": incident.ticket_number,
                "title": incident.title,
                "status": incident.status,
                "progress_message": progress_messages.get(
                    incident.status,
                    "Please contact the service team for an update.",
                ),
                "priority": incident.priority,
                "sla": incident.sla,
                "department_name": (
                    incident.department.name if incident.department else None
                ),
                "category_name": incident.category.name,
                "campus_name": incident.campus.name,
                "last_updated": incident.updated_at,
            }
        )
    except Incident.DoesNotExist:
        return Response(
            {"error": "Ticket not found"},
            status=status.HTTP_404_NOT_FOUND,
        )


@extend_schema(tags=["Incidents"], responses=IncidentSerializer)
@api_view(["GET"])
@permission_classes([IsAdminUser])
def incident_details(request, ticket_number):
    try:
        incident = Incident.objects.select_related(
            "department", "category", "subcategory", "campus"
        ).get(ticket_number=ticket_number)
        return Response(IncidentSerializer(incident).data)
    except Incident.DoesNotExist:
        return Response(
            {"error": "Incident not found"},
            status=status.HTTP_404_NOT_FOUND,
        )


@extend_schema(
    tags=["Incidents"],
    responses={200: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
@permission_classes([IsAdminUser])
def download_incident_attachment(request, attachment_id):
    attachment = get_object_or_404(IncidentAttachment, pk=attachment_id)
    response = FileResponse(
        attachment.file.open("rb"),
        as_attachment=True,
        filename=attachment.original_name,
        content_type="application/octet-stream",
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


@extend_schema(
    tags=["Services"],
    responses={200: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
@permission_classes([IsAdminUser])
def download_service_request_attachment(request, attachment_id):
    """Allow administrators to download supporting service-request files."""
    attachment = get_object_or_404(ServiceRequestAttachment, pk=attachment_id)
    response = FileResponse(
        attachment.file.open("rb"),
        as_attachment=True,
        filename=attachment.original_name,
        content_type="application/octet-stream",
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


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
        services = Service.objects.select_related(
            "category", "department"
        ).filter(is_active=True)

        search_query = request.query_params.get("search", "").strip()
        category_id = request.query_params.get("category")
        department_id = request.query_params.get("department")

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

    try:
        ticket = serializer.save(
            ticket_type="SERVICE",
            requester=user,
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
        existing = Ticket.objects.filter(
            idempotency_key=idempotency_key
        ).first()

        if existing is not None:
            return existing

    window_start = timezone.now() - timedelta(
        seconds=replay_window_seconds()
    )

    return (
        Ticket.objects.filter(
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
@api_view(["GET"])
def service_request_details(request, ticket_number):
    """Retrieve a service request if it belongs to the acting user."""
    user = current_user(request)
    ensure_profile(user)

    try:
        ticket = Ticket.objects.select_related("service").filter(
            owned_tickets_query(request, user),
            ticket_type="SERVICE",
            deleted_at__isnull=True,
        ).get(ticketNumber=ticket_number)
    except Ticket.DoesNotExist:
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
@permission_classes([IsAuthenticated])
def service_request_history_details(request, ticket_number):
    """Retrieve one service request owned by the authenticated user."""

    try:
        ticket = Ticket.objects.select_related(
            "service",
            "campus",
        ).get(
            ticketNumber=ticket_number,
            requester=request.user,
            ticket_type="SERVICE",
            deleted_at__isnull=True,
        )
    except Ticket.DoesNotExist:
        return Response(
            {"detail": "Service request not found."},
            status=status.HTTP_404_NOT_FOUND,
        )

    return Response(TicketSerializer(ticket).data)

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


@extend_schema(
    tags=["FAQs"],
    operation_id="list_department_faqs",
    responses={200: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
def department_faqs(request):
    """Return all department FAQs keyed by department name."""
    return Response(get_department_faqs())


class ProfileView(APIView):
    """The signed-in user's profile together with their account facts."""

    @extend_schema(tags=["Profile"], responses=UserProfileSerializer)
    def get(self, request):
        user = current_user(request)
        profile = ensure_profile(user)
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


class ProfileSettingsView(APIView):
    """Notification, security and appearance preferences for the user."""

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
        }
        serializer = UserSettingsWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        update_fields = []
        for key, value in serializer.validated_data.items():
            field = editable.get(key)
            if field and getattr(profile, field) != value:
                setattr(profile, field, value)
                update_fields.append(field)
        if update_fields:
            profile.save(update_fields=update_fields)
        return Response(UserProfileSerializer(profile).data)


class ProfileSessionListView(APIView):
    """The devices the user is currently signed in on."""

    @extend_schema(tags=["Profile"], responses=UserSessionSerializer(many=True))
    def get(self, request):
        user = current_user(request)
        ensure_profile(user)
        sessions = UserSession.objects.filter(user=user)
        return Response(UserSessionSerializer(sessions, many=True).data)


class ProfileSessionRevokeView(APIView):
    """Sign a device out. The user's own device cannot be revoked."""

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


class ProfilePasswordView(APIView):
    """Change the account password (current + new)."""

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


class NotificationListView(APIView):
    """The user's notifications (their own rows plus broadcasts)."""

    @extend_schema(
        tags=["Notifications"],
        responses=NotificationSerializer(many=True),
    )
    def get(self, request):
        user = current_user(request)
        ensure_profile(user)
        notifications = Notification.objects.filter(Q(user=user) | Q(user__isnull=True))
        return Response(NotificationSerializer(notifications, many=True).data)

    @extend_schema(tags=["Notifications"], request=None, responses={204: None})
    def delete(self, request):
        user = current_user(request)
        Notification.objects.filter(user=user).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class NotificationReadView(APIView):
    """Mark one notification as read."""

    @extend_schema(
        tags=["Notifications"],
        request=None,
        responses=NotificationSerializer,
    )
    def post(self, request, pk):
        user = current_user(request)
        notification = get_object_or_404(
            Notification, Q(user=user) | Q(user__isnull=True), pk=pk
        )
        if not notification.read:
            notification.read = True
            notification.save(update_fields=["read"])
        return Response(NotificationSerializer(notification).data)


class NotificationReadAllView(APIView):
    """Mark every notification as read."""

    @extend_schema(
        tags=["Notifications"],
        request=None,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        user = current_user(request)
        updated = Notification.objects.filter(user=user, read=False).update(read=True)
        return Response({"updated": updated})


class NotificationClearView(APIView):
    """Remove every notification for this user."""

    @extend_schema(tags=["Notifications"], request=None, responses={204: None})
    def post(self, request):
        user = current_user(request)
        Notification.objects.filter(user=user).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AppInfoView(APIView):
    """Version, build, support address and legal links for Settings."""

    @extend_schema(tags=["Settings"], responses=AppInfoSerializer)
    def get(self, request):
        return Response(AppInfoSerializer(ensure_app_info()).data)


class GeneralFaqListView(APIView):
    """The general/popular FAQs that are not tied to a department."""

    @extend_schema(
        tags=["FAQs"],
        responses=GeneralFaqSerializer(many=True),
    )
    def get(self, request):
        faqs = GeneralFaq.objects.all()
        return Response(GeneralFaqSerializer(faqs, many=True).data)


class PopularDepartmentListView(APIView):
    """Departments highlighted in the "Popular Category" row."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [AllowAny()]
        return [IsAdminUser()]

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

    @extend_schema(
        tags=["Incident Subcategories"],
        responses=SubcategorySerializer(many=True),
    )
    def get(self, request, pk):
        subcategories = (
            Subcategory.objects.select_related("category", "category__department")
            .filter(category__department_id=pk)
            .order_by("category__name", "name")
        )
        return Response(SubcategorySerializer(subcategories, many=True).data)


class BinTicketListView(APIView):
    """Tickets the user moved to the bin. They can only be restored."""

    @extend_schema(tags=["Tickets"], responses={200: OpenApiTypes.OBJECT})
    def get(self, request):
        user = current_user(request)
        ensure_profile(user)
        incidents = Incident.objects.select_related(
            "department", "category", "subcategory", "campus"
        ).filter(owned_tickets_query(request, user), deleted_at__isnull=False)
        service_tickets = Ticket.objects.select_related("service").filter(
            owned_tickets_query(request, user), deleted_at__isnull=False
        )
        items = [serialize_bin_incident(item) for item in incidents] + [
            serialize_bin_ticket(item) for item in service_tickets
        ]
        items.sort(key=lambda item: item["deletedAt"] or "", reverse=True)
        return Response({"count": len(items), "results": items})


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
        incident = Incident.objects.filter(ticket_number=ticket_number).first()
        ticket = Ticket.objects.filter(ticketNumber=ticket_number).first()

        if incident is None and ticket is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        target = incident if incident is not None else ticket
        target.deleted_at = timezone.now() if action == "delete" else None
        if incident is not None:
            incident.save(update_fields=["deleted_at"])
            payload = serialize_bin_incident(incident)
        else:
            ticket.save(update_fields=["deleted_at"])
            payload = serialize_bin_ticket(ticket)
        return Response(payload)


class MyTicketListView(APIView):
    """Every live (not binned) ticket the user has raised."""

    @extend_schema(tags=["Tickets"], responses={200: OpenApiTypes.OBJECT})
    def get(self, request):
        user = current_user(request)
        ensure_profile(user)
        include_binned = request.query_params.get("bin") in {"1", "true"}
        incidents = Incident.objects.select_related(
            "department", "category", "subcategory", "campus"
        ).filter(owned_tickets_query(request, user))
        service_tickets = Ticket.objects.select_related("service").filter(
            owned_tickets_query(request, user)
        )
        if not include_binned:
            incidents = incidents.filter(deleted_at__isnull=True)
            service_tickets = service_tickets.filter(deleted_at__isnull=True)
        items = [serialize_bin_incident(item) for item in incidents] + [
            serialize_bin_ticket(item) for item in service_tickets
        ]
        items.sort(key=lambda item: item["createdAt"] or "", reverse=True)
        return Response({"count": len(items), "results": items})


def serialize_bin_incident(incident):
    """Shared shape for incidents in the ticket list and the bin."""
    return {
        "id": incident.ticket_number,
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
    }


def serialize_bin_ticket(ticket):
    """Shared shape for service tickets in the ticket list and the bin."""
    return {
        "id": ticket.ticketNumber,
        "kind": "service",
        "categoryId": str(ticket.service.department_id) if ticket.service_id else "",
        "categoryName": ticket.category,
        "title": ticket.category,
        "subcategory": ticket.service.name if ticket.service_id else "",
        "location": "",
        "description": ticket.description,
        "campus": "",
        "status": ticket.status,
        "createdAt": ticket.createdAt,
        "deletedAt": ticket.deleted_at,
    }


@extend_schema(
    tags=["Services"],
    operation_id="get_service_details",
    responses={200: ServiceSerializer, 404: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
def service_details(request, pk):
    """Return details and form fields for one catalogue service."""
    service = get_object_or_404(
        Service.objects.select_related("category", "department"),
        pk=pk,
    )
    return Response(ServiceSerializer(service).data)
