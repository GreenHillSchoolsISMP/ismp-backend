
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes
from rest_framework import status

from .models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentAttachment,
    Subcategory,
)
from .serializers import (
    DepartmentSerializer,
    CategorySerializer,
    CampusSerializer,
    SubcategorySerializer,
    IncidentSerializer,
    TicketSerializer,
)
from ismp.help_content import get_info_content
from ismp.services import (
    determine_priority_and_sla,
    generate_ticket_number,
    validate_category_subcategory,
)


class DepartmentListView(APIView):

    @extend_schema(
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


class CampusListView(APIView):

    @extend_schema(
        responses=CampusSerializer(many=True),
    )
    def get(self, request):
        campuses = Campus.objects.all().order_by("name")
        serializer = CampusSerializer(campuses, many=True)
        return Response(serializer.data)


class IncidentSubmissionView(APIView):

    permission_classes = [AllowAny]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    @extend_schema(
        request=IncidentSerializer,
        responses={
            201: IncidentSerializer,
        },
    )
    def post(self, request):
        serializer = IncidentSerializer(
            data=request.data,
        )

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

        priority, sla = determine_priority_and_sla(
            subcategory,
        )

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

        serializer = IncidentSerializer(
            incidents,
            many=True,
        )

        return Response(serializer.data)


# RETRIEVE TICKET TRACKING INFORMATION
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
@api_view(["GET"])
@permission_classes([IsAdminUser])
def incident_details(request, ticket_number):
    try:
        incident = Incident.objects.select_related(
            "department",
            "category",
            "subcategory",
            "campus",
        ).get(
            ticket_number=ticket_number,
        )

        serializer = IncidentSerializer(incident)

        return Response(serializer.data)

    except Incident.DoesNotExist:
        return Response(
            {"error": "Incident not found"},
            status=status.HTTP_404_NOT_FOUND,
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


# REQUEST SERVICE
@extend_schema(
    request=TicketSerializer,
    responses={
        201: TicketSerializer,
    },
)
@api_view(["POST"])
def create_service(request):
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
@api_view(["GET"])
def help_info(request, key):
    content = get_info_content(key)

    if content is None:
        return Response(
            {"detail": "Help content not found."},
            status=status.HTTP_404_NOT_FOUND,
        )

    return Response(content)
