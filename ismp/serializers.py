import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework import serializers

from ismp.filevalidation import (
    validate_attachment_count,
    validate_file,
    validate_total_attachment_size,
)
from ismp.malware_scanning import (
    MalwareDetected,
    MalwareScannerUnavailable,
    scan_uploaded_file,
)
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentAttachment,
    Subcategory,
    Ticket,
    ServiceCategory,
    Service,
)

logger = logging.getLogger(__name__)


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


class CampusSerializer(serializers.ModelSerializer):

    class Meta:
        model = Campus
        fields = [
            "id",
            "name",
            "location",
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

    attachments = serializers.ListField(
        child=serializers.FileField(allow_empty_file=False),
        required=False,
        write_only=True,
    )

    attachment_count = serializers.IntegerField(
        source="attachments.count",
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
            "attachments",
            "attachment_count",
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
            "attachment_count",
        ]

    def validate_attachments(self, files):
        try:
            validate_attachment_count(files)
            validate_total_attachment_size(files)
        except ValidationError as error:
            raise serializers.ValidationError(error.messages) from error

        for uploaded_file in files:
            try:
                validate_file(uploaded_file)
            except ValidationError as error:
                raise serializers.ValidationError(error.messages) from error

            try:
                scan_uploaded_file(uploaded_file)
            except MalwareDetected as error:
                raise serializers.ValidationError(
                    "An uploaded file was identified as malware."
                ) from error
            except MalwareScannerUnavailable:
                raise

        return files

    def create(self, validated_data):
        uploaded_files = validated_data.pop("attachments", [])
        stored_files = []

        try:
            with transaction.atomic():
                incident = Incident.objects.create(**validated_data)
                for uploaded_file in uploaded_files:
                    original_name = (
                        uploaded_file.name.replace("\\", "/").rsplit("/", 1)[-1]
                    )[:255]
                    attachment = IncidentAttachment(
                        incident=incident,
                        original_name=original_name,
                        content_type=uploaded_file.content_type,
                        size=uploaded_file.size,
                    )
                    attachment.file.save(
                        uploaded_file.name,
                        uploaded_file,
                        save=False,
                    )
                    stored_files.append(
                        (attachment.file.storage, attachment.file.name)
                    )
                    attachment.save()
        except Exception:
            for storage, name in stored_files:
                try:
                    storage.delete(name)
                except Exception:
                    logger.exception(
                        "Failed to remove orphaned incident attachment %s",
                        name,
                    )
            raise

        return incident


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
