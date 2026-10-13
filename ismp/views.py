
from django.db.models import Q

from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny
from rest_framework.decorators import api_view
from rest_framework import status

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema

from .models import (
    Department,
    Category,
    Subcategory,
    Incident,
    Service,
)
from .serializers import (
    DepartmentSerializer,
    CategorySerializer,
    SubcategorySerializer,
    IncidentSerializer,
    TicketSerializer,
    ServiceSerializer,
)
from ismp.help_content import get_info_content
from ismp.services import (
    determine_priority_and_sla,
    generate_ticket_number,
    validate_category_subcategory,
)


class DepartmentListView(APIView):

    @extend_schema(
        operation_id="list_departments",
        responses=DepartmentSerializer(many=True),
    )
    def get(self, request):
        departments = Department.objects.all()
        serializer = DepartmentSerializer(
            departments,
            many=True,
        )
        return Response(serializer.data)


class CategoryListView(APIView):

    @extend_schema(
        operation_id="list_categories",
        responses=CategorySerializer(many=True),
    )
    def get(self, request):
        categories = Category.objects.select_related(
            "department",
        ).all()

        search_query = request.query_params.get(
            "search",
            "",
        ).strip()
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

        serializer = CategorySerializer(
            categories,
            many=True,
        )
        return Response(serializer.data)


class SubcategoryListView(APIView):

    @extend_schema(
        operation_id="list_subcategories",
        responses=SubcategorySerializer(many=True),
    )
    def get(self, request, category_id):
        subcategories = Subcategory.objects.filter(
            category_id=category_id,
        )

        serializer = SubcategorySerializer(
            subcategories,
            many=True,
        )
        return Response(serializer.data)


class IncidentSubmissionView(APIView):

    permission_classes = [AllowAny]

    @extend_schema(
        operation_id="submit_incident",
        request=IncidentSerializer,
        responses={201: IncidentSerializer},
    )
    def post(self, request):
        serializer = IncidentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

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

        if not validate_category_subcategory(
            category,
            subcategory,
        ):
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
        return [AllowAny()]

    @extend_schema(
        operation_id="list_incidents",
        responses=IncidentSerializer(many=True),
    )
    def get(self, request):
        incidents = Incident.objects.select_related(
            "department",
            "category",
            "subcategory",
            "campus",
        ).order_by("-created_at")

        serializer = IncidentSerializer(
            incidents,
            many=True,
        )
        return Response(serializer.data)


# RETRIEVE TICKET TRACKING INFORMATION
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

        response_data = {
            "ticket_number": incident.ticket_number,
            "status": incident.status,
            "priority": incident.priority,
            "sla": incident.sla,
            "department_name": (
                incident.department.name
                if incident.department
                else None
            ),
            "category_name": incident.category.name,
            "campus_name": incident.campus.name,
        }

        return Response(response_data)

    except Incident.DoesNotExist:
        return Response(
            {"error": "Ticket not found"},
            status=status.HTTP_404_NOT_FOUND,
        )


# RETRIEVE INCIDENT DETAILS
@extend_schema(
    operation_id="retrieve_incident_details",
    responses={
        200: IncidentSerializer,
        404: OpenApiTypes.OBJECT,
    },
)
@api_view(["GET"])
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
            "search",
            "",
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

        serializer = ServiceSerializer(
            services,
            many=True,
        )
        return Response(serializer.data)

    # Preserve existing service-ticket creation behaviour.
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


# GET HELP CONTENT FOR INFORMATION ICONS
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
