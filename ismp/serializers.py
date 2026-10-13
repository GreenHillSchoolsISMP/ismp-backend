
from rest_framework import serializers

from ismp.models import (
    Department,
    Category,
    Subcategory,
    Incident,
    Ticket,
    ServiceCategory,
    Service,
)


class DepartmentSerializer(serializers.ModelSerializer):

    class Meta:
        model = Department
        fields = [
            "id",
            "name",
            "description",
        ]


class ServiceCategorySerializer(serializers.ModelSerializer):

    class Meta:
        model = ServiceCategory
        fields = [
            "id",
            "name",
            "description",
        ]


class ServiceSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(
        source="category.name",
        read_only=True,
    )

    department_name = serializers.CharField(
        source="department.name",
        read_only=True,
    )

    class Meta:
        model = Service
        fields = [
            "id",
            "name",
            "description",
            "category",
            "category_name",
            "department",
            "department_name",
            "approval_person",
            "fulfilment_target",
            "requirements",
            "eligibility",
            "requires_purchase",
        ]


class CategorySerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(
        source="department.name",
        read_only=True,
        allow_null=True,
    )

    class Meta:
        model = Category
        fields = [
            "id",
            "name",
            "description",
            "department",
            "department_name",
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
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
        required=True,
    )

    department_name = serializers.CharField(
        source="department.name",
        read_only=True,
    )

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
            "department",
            "department_name",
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
            "department_name",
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
