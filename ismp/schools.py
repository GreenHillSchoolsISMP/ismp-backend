"""Schools that belong to a campus."""

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.models import Campus, School


class SchoolSerializer(serializers.ModelSerializer):
    class Meta:
        model = School
        fields = ["id", "name", "campus"]


class CampusSchoolListView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["Campuses"],
        summary="The schools of one campus",
        responses=SchoolSerializer(many=True),
    )
    def get(self, request, campus_id):
        if not Campus.objects.filter(pk=campus_id).exists():
            raise NotFound("Campus not found.")
        schools = School.objects.filter(campus_id=campus_id, is_active=True)
        return Response(SchoolSerializer(schools.order_by("name"), many=True).data)


def school_errors(campus, school):
    """Errors for a school that does not fit the campus chosen with it."""
    if school is None:
        return {}
    if campus is None:
        return {"school": "Select a campus before choosing a school."}
    if school.campus_id != campus.pk:
        return {"school": "This school does not belong to the selected campus."}
    if not school.is_active:
        return {"school": "This school is not currently available."}
    return {}
