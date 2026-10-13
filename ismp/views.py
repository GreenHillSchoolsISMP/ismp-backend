
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.pagination import PageNumberPagination
from drf_spectacular.utils import extend_schema
from .models import Incident
from .serializers import TicketSerializer
from rest_framework.decorators import api_view
from rest_framework import status

from ismp.help_content import get_info_content
from ismp.models import Category, Subcategory
from ismp.serializers import (
    CategorySerializer,
    SubcategorySerializer,
    IncidentSerializer,
)

from ismp.services import (
    determine_priority_and_sla,
    generate_ticket_number,
    validate_category_subcategory,
)


class CategoryListView(APIView):

    @extend_schema(
        responses=CategorySerializer(many=True),
    )
    def get(self, request):
        categories = Category.objects.all()

        search_query = request.query_params.get(
            "search",
            "",
        ).strip()

        if search_query:
            categories = categories.filter(
                name__icontains=search_query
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


class IncidentHistoryPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100




class IncidentHistoryView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Administrators can see every incident.
        # Other authenticated users see only their own incidents.
        if request.user.is_superuser:
            incidents = Incident.objects.all()
        else:
            incidents = Incident.objects.filter(
                requester=request.user
            )

        incidents = incidents.select_related(
            "category",
            "subcategory",
            "campus",
        ).order_by("-created_at", "-id")

        # Filter by incident status when requested.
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

        # Filter by category ID when requested.
        category_filter = request.query_params.get(
            "category", ""
        ).strip()

        if category_filter:
            if not category_filter.isdigit():
                return Response(
                    {"detail": "Category must be a valid category ID."},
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
                category_id=int(category_filter)
            )

        # Return paginated results.
        paginator = IncidentHistoryPagination()
        page = paginator.paginate_queryset(
            incidents,
            request,
            view=self,
        )

        serializer = IncidentSerializer(page, many=True)

        return paginator.get_paginated_response(serializer.data)


class IncidentSubmissionView(APIView):

    permission_classes = [AllowAny]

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

        category = serializer.validated_data["category"]
        subcategory = serializer.validated_data["subcategory"]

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
        return [AllowAny()]

    def get(self, request):
        incidents = Incident.objects.select_related(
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
            "category",
            "campus",
        ).get(ticket_number=ticket_number)

        # Provide a progress message based on the current status.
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
            "RESOLVED": (
                "Your incident has been resolved."
            ),
            "CLOSED": (
                "Your incident has been closed."
            ),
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


# RETRIEVE INCIDENT DETAILS
@api_view(["GET"])
def incident_details(request, ticket_number):
    try:
        incident = Incident.objects.select_related(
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
