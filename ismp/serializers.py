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

    class Meta:
        model = Incident
        fields = [
            "id",
            "category",
            "subcategory",
            "campus",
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
            "priority",
            "sla",
            "ticket_number",
            "status",
            "created_at",
        ]


class TicketSerializer(serializers.ModelSerializer):
    class Meta:
        model = Ticket
        fields = '__all__'
        read_only_fields = ['ticketNumber', 'status', 'createdAt', 'updatedAt']