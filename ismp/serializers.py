from rest_framework import serializers

from ismp.models import Category
from ismp.models import Subcategory, Incident
from .models import Ticket


class CategorySerializer(serializers.ModelSerializer):

    class Meta:
        model = Category
        fields = [
            "id",
            "name",
            "description",
        ]


class SubcategorySerializer(serializers.ModelSerializer):

    class Meta:
        model = Subcategory
        fields = [
            "id",
            "name",
            "priority",
            "sla",
            "description",
        ]


class IncidentSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(
        source="category.name",
        read_only=True,
    )

    subcategory_name = serializers.CharField(
        source="subcategory.name",
        read_only=True,
    )

    campus_name = serializers.CharField(
        source="campus.name",
        read_only=True,
    )

    class Meta:
        model = Incident
        fields = [
            "id",
            "category",
            "category_name",
            "subcategory",
            "subcategory_name",
            "campus",
            "campus_name",
            "reporter_name",
            "reporter_email",
            "reporter_phone",
            "title",
            "location",
            "required_by",
            "description",
            "priority",
            "sla",
            "ticket_number",
            "status",
            "created_at",
        ]

        read_only_fields = [
            "category_name",
            "subcategory_name",
            "campus_name",
            "priority",
            "sla",
            "ticket_number",
            "status",
            "created_at",
        ]


class TicketSerializer(serializers.ModelSerializer):

    class Meta:
        model = Ticket
        fields = "__all__"
        read_only_fields = [
            "ticketNumber",
            "ticket_type",
            "status",
            "createdAt",
            "updatedAt",
        ]
