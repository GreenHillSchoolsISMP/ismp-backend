
from typing import ClassVar

from django.db.models import Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema

from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.help_content import get_department_faqs, get_info_content
from ismp.services import (
    determine_priority_and_sla,
    generate_ticket_number,
    validate_category_subcategory,
)

from .models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentAttachment,
    Service,
    Subcategory,
)

from .serializers import (
    CampusSerializer,
    CategorySerializer,
    DepartmentSerializer,
    IncidentSerializer,
    ServiceSerializer,
    SubcategorySerializer,
    TicketSerializer,
)


class DepartmentListView(APIView):
    @extend_schema(responses=DepartmentSerializer(many=True))
    def get(self, request):
        departments = Department.objects.all()
        serializer = DepartmentSerializer(departments, many=True)
        return Response(serializer.data)


class CategoryListView(APIView):
    @extend_schema(responses=CategorySerializer(many=True))
    def get(self, request):
        categories = Category.objects.select_related("department").all()

        search_query = request.query_params.get("search", "").strip()
        department_id = request.query_params.get("department")

        if search_query:
            categories = categories.filter(
                name__icontains=search_query,
            )

        if department_id:
            if not department_id.isdigit():
                return Response(
                    {"detail": "Department must be a valid ID."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            categories = categories.filter(
                department_id=int(department_id),
            )

        serializer = CategorySerializer(categories, many=True)
        return Response(serializer.data)


class SubcategoryListView(APIView):
    @extend_schema(responses=SubcategorySerializer(many=True))
    def get(self, request, category_id):
        subcategories = Subcategory.objects.filter(
            category_id=category_id,
        )
        serializer = SubcategorySerializer(subcategories, many=True)
        return Response(serializer.data)


class CampusListView(APIView):
    @extend_schema(responses=CampusSerializer(many=True))
    def get(self, request):
        campuses = Campus.objects.all().order_by("name")
        serializer = CampusSerializer(campuses, many=True)
        return Response(serializer.data)


class IncidentHistoryPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100


class IncidentHistoryView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        # Administrators can see every incident.
        # Other authenticated users see only their own incidents.
        if request.user.is_superuser:
            incidents = Incident.objects.all()
        else:
            incidents = Incident.objects.filter(
                requester=request.user,
            )

        incidents = incidents.select_related(
            "category",
            "subcategory",
            "campus",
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

        category_filter = request.query_params.get(
            "category", "",
        ).strip()

        if category_filter:
            if not category_filter.isdigit():
                return Response(
                    {"detail": "Category must be a valid category ID."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if not Category.objects.filter(
                id=int(category_filter),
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
        return paginator.get_paginated_response(serializer.data)


class IncidentSubmissionView(APIView):
    permission_classes: ClassVar[list] = [AllowAny]
    parser_classes: ClassVar[list] = [
        JSONParser,
        FormParser,
        MultiPartParser,
    ]

    @extend_schema(
        request=IncidentSerializer,
        responses={201: IncidentSerializer},
    )
    def post(self, request):
        serializer = IncidentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # The reporter explicitly selects the department.
        department = serializer.validated_data["department"]
        category = serializer.validated_data["category"]
        subcategory = serializer.validated_data["subcategory"]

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
            requester=(
                request.user
                if request.user.is_authenticated
                else None
            ),
            priority=priority,
            sla=sla,
            ticket_number=generate_ticket_number(),
        )

        response_serializer = IncidentSerializer(incident)
        return Response(
            response_serializer.data,
            status=status.HTTP_201_CREATED,
        )

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAdminUser()]
        return [AllowAny()]

    def get(self, request):
        incidents = Incident.objects.select_related(
            "department",
            "category",
            "subcategory",
            "campus",
        ).order_by("-created_at")

        serializer = IncidentSerializer(incidents, many=True)
        return Response(serializer.data)


# PUBLIC TICKET TRACKING
@extend_schema(
    operation_id="track_ticket",
    responses={
        200: OpenApiTypes.OBJECT,
        404: OpenApiTypes.OBJECT,
    },
)
@api_view(["GET"])
def track_ticket(request, ticket_number):
    try:
        incident = Incident.objects.select_related(
            "department",
            "category",
            "campus",
        ).get(ticket_number=ticket_number)

        progress_messages = {
            "OPEN": (
                "Your incident has been received and is awaiting action."
            ),
            "IN_PROGRESS": (
                "Your incident is being worked on by the service team."
            ),
            "PENDING": (
                "Your incident is pending further action or information."
            ),
            "RESOLVED": "Your incident has been resolved.",
            "CLOSED": "Your incident has been closed.",
        }

        response_data = {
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
                incident.department.name
                if incident.department
                else None
            ),
            "category_name": incident.category.name,
            "campus_name": incident.campus.name,
            "last_updated": incident.updated_at,
        }

        return Response(response_data)

    except Incident.DoesNotExist:
        return Response(
            {"error": "Ticket not found"},
            status=status.HTTP_404_NOT_FOUND,
        )


# ADMIN INCIDENT DETAILS
@api_view(["GET"])
@permission_classes([IsAdminUser])
def incident_details(request, ticket_number):
    try:
        incident = Incident.objects.select_related(
            "department",
            "category",
            "subcategory",
            "campus",
        ).get(ticket_number=ticket_number)

        serializer = IncidentSerializer(incident)
        return Response(serializer.data)

    except Incident.DoesNotExist:
        return Response(
            {"error": "Incident not found"},
            status=status.HTTP_404_NOT_FOUND,
        )


# DOWNLOAD INCIDENT ATTACHMENTS
@api_view(["GET"])
@permission_classes([IsAdminUser])
def download_incident_attachment(request, attachment_id):
    attachment = get_object_or_404(
        IncidentAttachment,
        pk=attachment_id,
    )

    response = FileResponse(
        attachment.file.open("rb"),
        as_attachment=True,
        filename=attachment.original_name,
        content_type="application/octet-stream",
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


# SERVICE CATALOGUE AND SERVICE REQUEST TICKETS
@extend_schema(
    methods=["GET"],
    operation_id="list_catalogue_services",
    responses=ServiceSerializer(many=True),
)
@extend_schema(
    methods=["POST"],
    operation_id="create_service_ticket",
    request=TicketSerializer,
    responses={
        201: TicketSerializer,
        400: OpenApiTypes.OBJECT,
    },
)
@api_view(["GET", "POST"])
def create_service(request):
    if request.method == "GET":
        services = Service.objects.select_related(
            "category",
            "department",
        ).all()

        search_query = request.query_params.get(
            "search", "",
        ).strip()
        category_id = request.query_params.get("category")
        department_id = request.query_params.get("department")

        if search_query:
            services = services.filter(
                Q(name__icontains=search_query)
                | Q(description__icontains=search_query)
            )

        if category_id:
            if not category_id.isdigit():
                return Response(
                    {"detail": "Category must be a valid ID."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            services = services.filter(
                category_id=int(category_id),
            )

        if department_id:
            if not department_id.isdigit():
                return Response(
                    {"detail": "Department must be a valid ID."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            services = services.filter(
                department_id=int(department_id),
            )

        serializer = ServiceSerializer(services, many=True)
        return Response(serializer.data)

    serializer = TicketSerializer(data=request.data)

    if serializer.is_valid():
        serializer.save(ticket_type="SERVICE")
        return Response(
            serializer.data,
            status=status.HTTP_201_CREATED,
        )

    return Response(
        serializer.errors,
        status=status.HTTP_400_BAD_REQUEST,
    )


# HELP CONTENT FOR INFORMATION ICONS
@extend_schema(
    operation_id="get_help_info",
    responses={
        200: OpenApiTypes.OBJECT,
        404: OpenApiTypes.OBJECT,
    },
)
@api_view(["GET"])
def help_info(request, key):
    content = get_info_content(key)

    if content is None:
        return Response(
            {"detail": "Help content not found."},
            status=status.HTTP_404_NOT_FOUND,
        )

    return Response(content)


# DEPARTMENT FAQs
@extend_schema(
    operation_id="list_department_faqs",
    responses={200: OpenApiTypes.OBJECT},
)
@api_view(["GET"])
def department_faqs(request):
    """Return all department FAQs keyed by department name.

    The frontend resolves a department's FAQs from this single payload so
    the FAQ content can be maintained in the backend.
    """
    return Response(get_department_faqs())

