from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny
from drf_spectacular.utils import extend_schema

from ismp.models import Category, Subcategory
from ismp.serializers import CategorySerializer, SubcategorySerializer, IncidentSerializer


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

        serializer = CategorySerializer(
            categories,
            many=True
        )

        return Response(serializer.data)


class SubcategoryListView(APIView):

    @extend_schema(
        responses=SubcategorySerializer(many=True),
    )
    def get(self, request, category_id):

        subcategories = Subcategory.objects.filter(
            category_id=category_id
        )

        serializer = SubcategorySerializer(
            subcategories,
            many=True
        )

        return Response(serializer.data)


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
            data=request.data
        )

        serializer.is_valid(
            raise_exception=True
        )

        category = serializer.validated_data["category"]
        subcategory = serializer.validated_data["subcategory"]

        if not validate_category_subcategory(
            category,
            subcategory
        ):
            return Response(
                {
                    "detail": (
                        "Selected subcategory does not "
                        "belong to the selected category."
                    )
                },
                status=400
            )

        priority, sla = determine_priority_and_sla(
            subcategory
        )

        incident = serializer.save(
            requester=request.user
            if request.user.is_authenticated
            else None,
            priority=priority,
            sla=sla,
            ticket_number=generate_ticket_number(),
        )

        response_serializer = IncidentSerializer(
            incident
        )

        return Response(
            response_serializer.data,
            status=201
        )