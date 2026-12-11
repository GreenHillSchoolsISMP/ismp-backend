
import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from ismp.schools import school_errors
from ismp.audit import record_status_history_started, record_ticket_created
from ismp.booking_availability import STATUS_TAKEN, check_availability
from ismp.filevalidation import (
    validate_attachment_count,
    validate_file,
    validate_photo,
    validate_total_attachment_size,
)

# TEMPORARILY DISABLED: ClamAV is not available on the deployed backend.
# from ismp.malware_scanning import (
# #     MalwareDetected,
# #     MalwareScannerUnavailable,
# #     scan_uploaded_file,
# )
from ismp.models import (
    AppInfo,
    Campus,
    Category,
    Department,
    DepartmentFaq,
    GeneralFaq,
    Incident,
    IncidentAttachment,
    IncidentTitleOption,
    Notification,
    PopularDepartment,
    RoutingRule,
    Service,
    ServiceCategory,
    ServiceRequest,
    ServiceRequestAttachment,
    ServiceSubcategory,
    ServiceTitleOption,
    SLATarget,
    Subcategory,
    UserProfile,
    UserSession,
)
from ismp.serviceformvalidation import (
    collect_form_definition_errors,
    collect_service_detail_errors,
)
from ismp.sla_config import load_calendar
from ismp.sla_display import requester_sla_fields, sla_display_fields
from ismp.sla_service import start_service_clock
from ismp.ticket_closure_info import closure_fields

logger = logging.getLogger(__name__)


MAX_DEPARTMENT_IMAGE_SIZE = 5 * 1024 * 1024


class OptionalBooleanField(serializers.BooleanField):
    """A yes/no that stays as it was when the request does not mention it.

    An ordinary boolean reads a missing form-data key as "off", which would
    switch things off for a client that simply did not send the box.
    """

    default_empty_html = serializers.empty


def ensure_department_categories(department):
    """Give a department the categories the flows it is in start from.

    A department in the incident flow gets an incident category named after
    it, and one in the service flow gets a service category, so its card works
    at once. A department that already has categories keeps them: editing its
    details never adds another, and one kept only for its FAQs gets none.
    """
    if department.offers_incidents and not Category.objects.filter(
        department=department
    ).exists():
        Category.objects.create(department=department, name=department.name)

    if department.offers_services and not ServiceCategory.objects.filter(
        department=department
    ).exists():
        service_category, created = ServiceCategory.objects.get_or_create(
            name=department.name,
            defaults={"department": department},
        )
        if not created and service_category.department_id is None:
            service_category.department = department
            service_category.save(update_fields=["department"])


class DepartmentSerializer(serializers.ModelSerializer):
    assignment_method = serializers.ChoiceField(
        choices=Department.ASSIGNMENT_METHOD_CHOICES,
        read_only=True,
    )
    # The picture is uploaded here and read back through `image_url`.
    image = serializers.FileField(
        required=False, allow_null=True, write_only=True
    )
    remove_image = serializers.BooleanField(
        required=False, default=False, write_only=True
    )
    offers_incidents = OptionalBooleanField(required=False)
    offers_services = OptionalBooleanField(required=False)
    image_url = serializers.SerializerMethodField()

    class Meta:
        model = Department
        fields = [
            "id",
            "name",
            "short_name",
            "tagline",
            "description",
            "about",
            "assignment_method",
            "offers_incidents",
            "offers_services",
            "image",
            "remove_image",
            "image_url",
        ]

    def validate_image(self, file):
        if file is None:
            return file
        try:
            validate_photo(file)
            validate_file(file)
        except ValidationError as error:
            raise serializers.ValidationError(error.messages) from error
        if file.size > MAX_DEPARTMENT_IMAGE_SIZE:
            raise serializers.ValidationError(
                "A department picture cannot exceed 5 MB."
            )
        return file

    def get_image_url(self, department):
        """Where the picture is served from, or None when there is none.

        It is a path on this API, not a storage link, so it works whether the
        file sits on disk or in a private bucket. The file name in the query
        changes with each upload, so a new picture is never served from cache.
        """
        if not department.image:
            return None
        version = department.image.name.rsplit("/", 1)[-1]
        return f"/api/v1/departments/{department.pk}/image/?v={version}"

    @transaction.atomic
    def create(self, validated_data):
        validated_data.pop("remove_image", None)
        department = super().create(validated_data)
        ensure_department_categories(department)
        return department

    def update(self, instance, validated_data):
        remove = validated_data.pop("remove_image", False)
        replacing = bool(validated_data.get("image"))
        old_image = instance.image if (remove or replacing) else None
        if remove and not replacing:
            validated_data["image"] = None
        old_name = old_image.name if old_image else ""
        old_storage = old_image.storage if old_image else None
        department = super().update(instance, validated_data)
        # Turning a flow on gives the department its starting category.
        ensure_department_categories(department)
        if old_name and department.image.name != old_name:
            old_storage.delete(old_name)
        return department


class DepartmentAssignmentMethodSerializer(serializers.Serializer):
    department_id = serializers.IntegerField(read_only=True)
    department_name = serializers.CharField(read_only=True)
    assignment_method = serializers.ChoiceField(
        choices=Department.ASSIGNMENT_METHOD_CHOICES,
    )


class ServiceCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = ServiceCategory
        fields = [
            "id",
            "name",
            "description",
            "department"
        ]


class ServiceSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(
        source="category.name",
        read_only=True,
        allow_null=True,
    )
    department_name = serializers.CharField(
        source="department.name",
        read_only=True,
    )
    service_subcategory_name = serializers.CharField(
        source="service_subcategory.name",
        read_only=True,
        allow_null=True,
    )

    class Meta:
        model = Service
        fields = [
            "id",
            "name",
            "description",
            "category",
            "category_name",
            "service_subcategory",
            "service_subcategory_name",
            "department",
            "department_name",
            "approval_person",
            "fulfilment_target",
            "advance_notice",
            "requirements",
            "eligibility",
            "requires_purchase",
            "fulfilment_kind",
            "is_active",
            "form_fields",
        ]
        extra_kwargs = {
            "category": {"required": False, "allow_null": True},
        }

    def validate_form_fields(self, value):
        # The questions a service asks: refuse a definition the request form
        # could not draw or the answer checks could not apply.
        errors = collect_form_definition_errors(value)
        if errors:
            raise serializers.ValidationError(errors)
        return value

    def validate(self, attrs):
        department = attrs.get("department") or (
            self.instance.department if self.instance else None
        )

        # A service filed under a subcategory takes that subcategory's
        # category, and the subcategory must belong to the same department.
        subcategory = attrs.get("service_subcategory")
        if subcategory is not None:
            parent = subcategory.service_category
            if parent is None:
                raise serializers.ValidationError(
                    {"service_subcategory": ["This subcategory has no category."]}
                )
            if (
                department
                and parent.department_id
                and parent.department_id != department.pk
            ):
                raise serializers.ValidationError(
                    {
                        "service_subcategory": [
                            "This subcategory belongs to another department."
                        ]
                    }
                )
            attrs["category"] = parent

        # Keep the legacy category in step with the department, so the
        # catalogue never needs a separate category to be chosen.
        if (
            department
            and not attrs.get("category")
            and not (self.instance and self.instance.category_id)
        ):
            category, _ = ServiceCategory.objects.get_or_create(
                name=department.name,
                defaults={"department": department},
            )
            attrs["category"] = category
        return attrs

class ServiceSubcategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = ServiceSubcategory
        fields = ["id", "name", "service_category"]


def _reject_other_title(value):
    """"Other" is added by the form itself, so it is never stored as a title."""
    title = " ".join(value.split())
    if title.lower() in {"other", "others"}:
        raise serializers.ValidationError(
            'Leave out "Other": the form always offers it.'
        )
    return title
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
    category_name = serializers.CharField(
        source="category.name",
        read_only=True,
    )
    department = serializers.IntegerField(
        source="category.department_id",
        read_only=True,
    )
    department_name = serializers.CharField(
        source="category.department.name",
        read_only=True,
        allow_null=True,
    )
    priority = serializers.ChoiceField(
        choices=Subcategory.PRIORITY_CHOICES,
        required=True,
    )
    sla = serializers.CharField(
        required=True,
        allow_blank=False,
        trim_whitespace=True,
    )

    class Meta:
        model = Subcategory
        fields = [
            "id",
            "name",
            "priority",
            "sla",
            "is_active",
            "description",
            "category",
            "category_name",
            "department",
            "department_name",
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
        required=False,
    )
    category = serializers.PrimaryKeyRelatedField(
        queryset=Category.objects.all(),
        required=False,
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
    school_name = serializers.CharField(
        source="school.name",
        read_only=True,
        allow_null=True,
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
    website = serializers.CharField(
        required=False,
        allow_blank=True,
        write_only=True,
        help_text="Spam trap. Leave empty.",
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
            "school",
            "school_name",
            "reporter_name",
            "reporter_email",
            "reporter_phone",
            "is_anonymous",
            "reporter_role",
            "consent_given",
            "consent_at",
            "latitude",
            "longitude",
            "source",
            "title",
            "location",
            "required_by",
            "description",
            "priority",
            "sla",
            "sla_due_at",
            "ticket_number",
            "status",
            "resolution_summary",
            "resolved_at",
            "created_at",
            "attachments",
            "attachment_count",
            "website",
        ]
        read_only_fields = [
                        "department_name",
            "category_name",
            "subcategory_name",
            "campus_name",
            "priority",
            "sla",
            "sla_due_at",
            "ticket_number",
            "status",
            "created_at",
            "attachment_count",
            "consent_at",
            "source",
            "resolution_summary",
            "resolved_at",
        ]

        extra_kwargs = {
            "latitude": {"min_value": -90, "max_value": 90},
            "longitude": {"min_value": -180, "max_value": 180},
        }

    def validate_attachments(self, files):
        try:
            validate_attachment_count(files)
            validate_total_attachment_size(files)
        except ValidationError as error:
            raise serializers.ValidationError(error.messages) from error

        for uploaded_file in files:
            try:
                validate_file(uploaded_file)
                # An incident report takes photos only, public or signed in.
                validate_photo(uploaded_file)
            except ValidationError as error:
                raise serializers.ValidationError(error.messages) from error
# TEMPORARILY DISABLED: ClamAV is not available on the deployed backend.
            # try:
            #     scan_uploaded_file(uploaded_file)
            # except MalwareDetected as error:
            #     raise serializers.ValidationError(
            #         "An uploaded file was identified as malware."
            #     ) from error
            # except MalwareScannerUnavailable:
            #     raise

        return files

    def validate_subcategory(self, value):
        # Retired categories stay valid for tickets that already use them,
        # but cannot be chosen for new reports.
        unchanged = (
            self.instance is not None
            and self.instance.subcategory_id == value.pk
        )
        if not value.is_active and not unchanged:
            raise serializers.ValidationError(
                "This category is no longer available for new reports."
            )
        return value
    
    def to_representation(self, instance):
        data = super().to_representation(instance)
        data.update(closure_fields(instance))
        if not self.context.get("include_sla"):
            data.update(requester_sla_fields(instance))
            return data
        if "sla_calendar" not in self.context:
            self.context["sla_calendar"] = load_calendar()
        data["sla_due_at"] = instance.sla_due_at
        data.update(
            sla_display_fields(
                instance, timezone.now(), self.context["sla_calendar"]
            )
        )
        return data

    def validate(self, attrs):
        if "school" in attrs or "campus" in attrs:
            _campus = attrs.get("campus", getattr(self.instance, "campus", None))
            _school = attrs.get("school", getattr(self.instance, "school", None))
            _school_errors = school_errors(_campus, _school)
            if _school_errors:
                raise serializers.ValidationError(_school_errors)
        # An anonymous report keeps no contact details, even if the
        # client sent some by mistake.
                # Honeypot: real people never see this field, bots fill it in.
        honeypot = attrs.pop("website", "")
        is_public = bool(self.context.get("public_mode"))
        if honeypot and is_public:
            raise serializers.ValidationError(
                "Unable to submit this report."
            )
        
        if attrs.get("is_anonymous"):
            attrs["reporter_name"] = ""
            attrs["reporter_email"] = ""
            attrs["reporter_phone"] = ""
            attrs["consent_given"] = False

        
        has_contact = any(
            attrs.get(field)
            for field in ("reporter_name", "reporter_email", "reporter_phone")
        )
        if is_public and has_contact and not attrs.get("consent_given"):
            raise serializers.ValidationError(
                {
                    "consent_given": (
                        "Please agree to be contacted, "
                        "or choose to report anonymously."
                    )
                }
            )
        # A map pin needs both numbers, or neither.
        latitude = attrs.get("latitude")
        longitude = attrs.get("longitude")
        if (latitude is None) != (longitude is None):
            raise serializers.ValidationError(
                {"latitude": "Send both latitude and longitude, or neither."}
            )

        return attrs
    
    def create(self, validated_data):
        uploaded_files = validated_data.pop("attachments", [])
        stored_files = []

        try:
            with transaction.atomic():
                incident = Incident.objects.create(**validated_data)
                record_status_history_started("incident", incident)
                record_ticket_created("incident", incident)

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

class IncidentTitleOptionSerializer(serializers.ModelSerializer):
    """What the public report page reads: just the title text."""

    class Meta:
        model = IncidentTitleOption
        fields = ["id", "title"]


class ServiceTitleOptionSerializer(serializers.ModelSerializer):
    """What the public request page reads: just the title text."""

    class Meta:
        model = ServiceTitleOption
        fields = ["id", "title"]


class IncidentTitleOptionAdminSerializer(serializers.ModelSerializer):
    """What an administrator adds, edits and lists."""

    class Meta:
        model = IncidentTitleOption
        fields = ["id", "title", "subcategory", "sort_order", "is_active"]

    def validate_title(self, value):
        return _reject_other_title(value)


class ServiceTitleOptionAdminSerializer(serializers.ModelSerializer):
    """What an administrator adds, edits and lists."""

    class Meta:
        model = ServiceTitleOption
        fields = ["id", "title", "service", "sort_order", "is_active"]

    def validate_title(self, value):
        return _reject_other_title(value)


class ServiceRequestHistorySerializer(serializers.ModelSerializer):
    service_name = serializers.CharField(
        source="service.name",
        read_only=True,
        allow_null=True,
    )
    campus_name = serializers.CharField(
        source="campus.name",
        read_only=True,
        allow_null=True,
    )
    attachment_count = serializers.IntegerField(
        read_only=True,
        default=0,
    )

    class Meta:
        model = ServiceRequest
        fields = [
            "ticketNumber",
            "service_name",
            "createdAt",
            "campus_name",
            "status",
            "attachment_count",
        ]


class TicketSerializer(serializers.ModelSerializer):
    service_name = serializers.CharField(
        source="service.name",
        read_only=True,
        allow_null=True,
    )
    campus_name = serializers.CharField(
        source="campus.name",
        read_only=True,
        allow_null=True,
    )
    school_name = serializers.CharField(
        source="school.name",
        read_only=True,
        allow_null=True,
    )
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
        required=False,
        allow_null=True,
    )
    service_details = serializers.JSONField(required=False)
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
        model = ServiceRequest
        fields = [
            "id",
            "ticketNumber",
            "ticket_type",
            "status",
            "resolution_summary",
            "resolved_at",
            "service_subcategory",
            "service",
            "service_other",
            "service_name",
            "requester",
            "department",
            "campus",
            "campus_name",
            "school",
            "school_name",
            "required_by",
            "category",
            "description",
            "reportedBy",
            "title",
            "service_location",
            "urgency",
            "business_justification",
            "service_details",
            "attachments",
            "attachment_count",
            "declined_at",
            "decline_reason",
            "deleted_at",
            "createdAt",
            "updatedAt",
        ]
        read_only_fields = [
            "id",
            "ticketNumber",
            "ticket_type",
            "status",
            "requester",
            "reportedBy",
            "service_name",
            "campus_name",
            "deleted_at",
            "createdAt",
            "updatedAt",
            "attachment_count",
            "resolution_summary",
            "resolved_at",
            "declined_at",
            "decline_reason",
        ]
        extra_kwargs = {
            "service_location": {"required": False, "allow_blank": True},
        }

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

# TEMPORARILY DISABLED: ClamAV is not available on the deployed backend.
            # try:
            #     scan_uploaded_file(uploaded_file)
            # except MalwareDetected as error:
            #     raise serializers.ValidationError(
            #         "An uploaded file was identified as malware."
            #     ) from error
            # except MalwareScannerUnavailable:
            #     raise

        return files

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data.update(closure_fields(instance))
        if not self.context.get("include_sla"):
            data.update(requester_sla_fields(instance))
            return data
        if "sla_calendar" not in self.context:
            self.context["sla_calendar"] = load_calendar()
        data["sla_due_at"] = instance.sla_due_at
        data.update(
            sla_display_fields(
                instance, timezone.now(), self.context["sla_calendar"]
            )
        )
        return data

    def create(self, validated_data):
        uploaded_files = validated_data.pop("attachments", [])

        # Supporting documents are only accepted for service requests.
        ticket_type = validated_data.get("ticket_type")
        if uploaded_files and ticket_type != "SERVICE":
            raise serializers.ValidationError(
                {
                    "attachments": [
                        (
                        "Supporting documents can only be uploaded "
                        "with service requests."
                        )
                    ]
                }
            )

        if ticket_type == "SERVICE":
            # Attribution and opening status belong to the server.
            acting_user = self.context.get("acting_user")

            if acting_user is None:
                validated_data.setdefault("reportedBy", "")
            else:
                validated_data["reportedBy"] = (
                    acting_user.get_full_name().strip()
                    or acting_user.get_username()
                )

            service = validated_data.get("service")
            needs_approval = (
                service is not None and service.requires_purchase
            )
            validated_data.setdefault(
                "status",
                "PENDING_APPROVAL" if needs_approval else "SUBMITTED",
            )
            validated_data.update(
                start_service_clock(
                    validated_data.get("urgency", ""), timezone.now()
                )
            )

        stored_files = []

        try:
            with transaction.atomic():
                ticket = ServiceRequest.objects.create(**validated_data)
                record_status_history_started("service", ticket)
                record_ticket_created("service", ticket)

                for uploaded_file in uploaded_files:
                    original_name = (
                        uploaded_file.name.replace("\\", "/").rsplit("/", 1)[-1]
                    )[:255]

                    attachment = ServiceRequestAttachment(
                        ticket=ticket,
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
                        "Failed to remove orphaned service-request attachment %s",
                        name,
                    )
            raise

        return ticket

    def validate(self, attrs):
        if "school" in attrs or "campus" in attrs:
            _campus = attrs.get("campus", getattr(self.instance, "campus", None))
            _school = attrs.get("school", getattr(self.instance, "school", None))
            _school_errors = school_errors(_campus, _school)
            if _school_errors:
                raise serializers.ValidationError(_school_errors)
        if self.context.get("ticket_type") != "SERVICE":
            return attrs

        service = attrs.get("service")
        service_other = (attrs.get("service_other") or "").strip()
        attrs["service_other"] = service_other

        if service and service_other:
            raise serializers.ValidationError(
                {"service_other": ["Choose a listed service or type your own, not both."]}
            )
        if not service and not service_other:
            raise serializers.ValidationError({"service": "Select a service."})

        if not attrs.get("campus"):
            raise serializers.ValidationError(
                {"campus": "Select the campus for this request."}
            )

        if service is not None and not service.is_active:
            raise serializers.ValidationError(
                {"service": ["The selected service is not currently available."]}
            )

        errors = {}
        required_text = {
            "title": "Enter a title for this request.",
        }
        for field, message in required_text.items():
            value = attrs.get(field)
            if not isinstance(value, str) or not value.strip():
                errors[field] = [message]
        if errors:
            raise serializers.ValidationError(errors)

        required_by = attrs.get("required_by")
        if required_by and required_by < timezone.now():
            raise serializers.ValidationError(
                {"required_by": ["Choose a date and time in the future."]}
            )

        if service is None:
            self._route_other_service(attrs)
            return attrs

        # The subcategory, when sent, must be the service's own.
        subcategory = attrs.get("service_subcategory")
        if subcategory is None:
            attrs["service_subcategory"] = service.service_subcategory
        elif subcategory.pk != service.service_subcategory_id:
            raise serializers.ValidationError(
                {
                    "service_subcategory": [
                        "The selected service does not belong to the selected subcategory."
                    ]
                }
            )

        # The responsible department always follows the selected service.
        department = attrs.get("department")
        if department is None:
            attrs["department"] = service.department
        elif department.pk != service.department_id:
            raise serializers.ValidationError(
                {
                    "department": [
                        ("The responsible department is determined by "
                        "the selected service.")
                    ]
                }
            )

        detail_errors = collect_service_detail_errors(
            service, attrs.get("service_details") or {}
        )
        if detail_errors:
            raise serializers.ValidationError({"service_details": detail_errors})

        # Something that is already booked for those times cannot be asked for.
        taken = check_availability(
            attrs["department"],
            attrs["campus"],
            attrs.get("service_details") or {},
            attrs.get("title", ""),
        )
        if taken["status"] == STATUS_TAKEN:
            raise serializers.ValidationError(
                {"service_details": {taken.get("field") or "detail": [taken["message"]]}}
            )
        return attrs

    @staticmethod
    def _route_other_service(attrs):
        """A typed-in service goes to the department of the chosen category."""
        department = attrs.get("department")
        if department is None:
            raise serializers.ValidationError(
                {"department": ["Choose the category this request belongs to."]}
            )
        if not ServiceCategory.objects.filter(department=department).exists():
            raise serializers.ValidationError(
                {"department": ["This category cannot take other service requests."]}
            )
        subcategory = attrs.get("service_subcategory")
        if subcategory is not None and (
            subcategory.service_category is None
            or subcategory.service_category.department_id != department.pk
        ):
            raise serializers.ValidationError(
                {"service_subcategory": ["That subcategory is not in this category."]}
            )
        if not attrs.get("category"):
            attrs["category"] = department.name
class UserSessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserSession
        fields = [
            "id",
            "device",
            "network",
            "is_current",
            "last_active",
        ]


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = [
            "id",
            "kind",
            "title",
            "message",
            "read",
            "ticket_number",
            "created_at",
        ]


class UserProfileSerializer(serializers.ModelSerializer):
    """Profile detail, flattened for the frontend's profile object."""

    username = serializers.CharField(read_only=True)
    email = serializers.CharField(read_only=True)
    campus_name = serializers.CharField(
        source="campus.name",
        read_only=True,
        allow_null=True,
    )
    department_name = serializers.CharField(
        source="department.name",
        read_only=True,
        allow_null=True,
    )
    initials = serializers.SerializerMethodField()

    class Meta:
        model = UserProfile
        fields = [
            "id",
            "full_name",
            "username",
            "email",
            "phone",
            "campus",
            "campus_name",
            "department",
            "department_name",
            "role",
            "bio",
            "avatar",
            "initials",
            "two_factor",
            "login_alerts",
            "last_login_at",
            "password_changed_at",
            "notify_ticket_updates",
            "notify_reminders",
            "notify_announcements",
            "notify_email_digest",
            "theme",
            "reduce_motion",
            "is_away",
            "away_until",
        ]
        read_only_fields = [
            "username",
            "email",
            "campus_name",
            "department_name",
            "initials",
            "last_login_at",
            "password_changed_at",
        ]

    @extend_schema_field(serializers.CharField())
    def get_initials(self, obj):
        name = obj.full_name or obj.user.get_username()
        parts = [part for part in name.split() if part]

        if not parts:
            return "GH"
        if len(parts) == 1:
            return parts[0][:2].upper()

        return (parts[0][0] + parts[-1][0]).upper()


class UserProfileWriteSerializer(serializers.Serializer):
    """Validates the editable part of a profile update."""

    full_name = serializers.CharField(
        max_length=150,
        required=False,
        allow_blank=True,
    )
    phone = serializers.CharField(
        max_length=30,
        required=False,
        allow_blank=True,
    )
    role = serializers.ChoiceField(
        choices=UserProfile.ROLE_CHOICES,
        required=False,
    )
    bio = serializers.CharField(
        required=False,
        allow_blank=True,
    )
    avatar = serializers.CharField(
        required=False,
        allow_blank=True,
    )
    campus = serializers.PrimaryKeyRelatedField(
        queryset=Campus.objects.all(),
        required=False,
        allow_null=True,
    )
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
        required=False,
        allow_null=True,
    )
    username = serializers.CharField(
        max_length=150,
        required=False,
        allow_blank=False,
    )
    email = serializers.EmailField(
        required=False,
        allow_blank=False,
    )


class AppInfoSerializer(serializers.ModelSerializer):
    links = serializers.SerializerMethodField()

    class Meta:
        model = AppInfo
        fields = [
            "application",
            "version",
            "build",
            "environment",
            "support_email",
            "links",
        ]

    @extend_schema_field(
        serializers.ListField(
            child=serializers.DictField(
                child=serializers.CharField(allow_blank=True)
            )
        )
    )
    def get_links(self, obj):
        return [
            {
                "label": link.label,
                "description": link.description,
                "url": link.url,
                "icon": link.icon,
            }
            for link in obj.links.all()
        ]


class UserSettingsWriteSerializer(serializers.Serializer):
    """Validates the toggles shown on the Settings page."""

    two_factor = serializers.BooleanField(required=False)
    login_alerts = serializers.BooleanField(required=False)
    notify_ticket_updates = serializers.BooleanField(required=False)
    notify_reminders = serializers.BooleanField(required=False)
    notify_announcements = serializers.BooleanField(required=False)
    notify_email_digest = serializers.BooleanField(required=False)
    reduce_motion = serializers.BooleanField(required=False)
    is_away = serializers.BooleanField(required=False)
    away_until = serializers.DateField(required=False, allow_null=True)

    theme = serializers.ChoiceField(
        choices=UserProfile.THEME_CHOICES,
        required=False,
    )


class PasswordChangeSerializer(serializers.Serializer):
    """Current and new password for the change-password dialog."""

    current_password = serializers.CharField(
        required=False,
        allow_blank=True,
        write_only=True,
    )
    new_password = serializers.CharField(
        min_length=8,
        write_only=True,
    )
    confirm_password = serializers.CharField(
        required=False,
        allow_blank=True,
        write_only=True,
    )

    def validate(self, attrs):
        confirm = attrs.get("confirm_password")

        if confirm and confirm != attrs["new_password"]:
            raise serializers.ValidationError(
                {"confirm_password": ["The passwords do not match."]}
            )

        return attrs


class GeneralFaqSerializer(serializers.ModelSerializer):
    class Meta:
        model = GeneralFaq
        fields = ["id", "question", "answer"]

class DepartmentFaqAdminSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(
        source="department.name", read_only=True
    )

    class Meta:
        model = DepartmentFaq
        fields = [
            "id",
            "department",
            "department_name",
            "question",
            "answer",
            "position",
            "is_active",
        ]


class PopularDepartmentSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(
        source="department.id",
        read_only=True,
    )
    name = serializers.CharField(
        source="department.name",
        read_only=True,
    )
    short_name = serializers.CharField(
        source="department.short_name",
        read_only=True,
    )
    tagline = serializers.CharField(
        source="department.tagline",
        read_only=True,
    )
    description = serializers.CharField(
        source="department.description",
        read_only=True,
    )

    class Meta:
        model = PopularDepartment
        fields = ["id", "name", "short_name", "tagline", "description"]


class PopularDepartmentWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = PopularDepartment
        fields = ["department", "position"]
        extra_kwargs = {
            "position": {"required": False},
        }

    def validate_department(self, department):
        popular_entries = PopularDepartment.objects.filter(
            department=department,
        )

        if self.instance is not None:
            popular_entries = popular_entries.exclude(pk=self.instance.pk)

        if popular_entries.exists():
            raise serializers.ValidationError(
                "This department is already marked as popular."
            )

        return department


class RoutingRuleSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(
        source="category.name", read_only=True, allow_null=True
    )
    campus_name = serializers.CharField(
        source="campus.name", read_only=True, allow_null=True
    )
    destination_campus_name = serializers.CharField(
        source="destination_campus.name",
        read_only=True,
        allow_null=True,
    )

    class Meta:
        model = RoutingRule
        fields = [
            "id",
            "ticket_type",
            "category",
            "category_name",
            "campus",
            "campus_name",
            "destination_campus",
            "destination_campus_name",
            "is_default",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate(self, attrs):
        ticket_type = attrs.get(
            "ticket_type",
            self.instance.ticket_type if self.instance else None,
        )
        category = attrs.get(
            "category",
            self.instance.category if self.instance else None,
        )
        campus = attrs.get(
            "campus",
            self.instance.campus if self.instance else None,
        )
        destination_campus = attrs.get(
            "destination_campus",
            self.instance.destination_campus if self.instance else None,
        )
        is_default = attrs.get(
            "is_default",
            self.instance.is_default if self.instance else False,
        )

        if is_default and (category or campus):
            raise serializers.ValidationError(
                "A default rule cannot specify a category or campus."
            )
        if ticket_type == "SERVICE" and category:
            raise serializers.ValidationError(
                {
                    "category": (
                        "Service request rules cannot use an incident "
                        "category. Use a campus-only or default rule."
                    )
                }
            )

        if (
            campus
            and destination_campus
            and campus.pk != destination_campus.pk
            and not is_default
        ):
            # Routing to a different campus is intentional.
            pass

        matching_rules = RoutingRule.objects.filter(
            ticket_type=ticket_type,
            category=category,
            campus=campus,
            is_default=is_default,
        )

        if self.instance:
            matching_rules = matching_rules.exclude(pk=self.instance.pk)

        if matching_rules.exists():
            raise serializers.ValidationError(
                "A matching routing rule already exists."
            )

        return attrs

class SLATargetSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(
        source="category.name",
        read_only=True,
    )

    class Meta:
        model = SLATarget
        fields = [
            "id",
            "category",
            "category_name",
            "priority",
            "target_minutes",
            "at_risk_minutes",
            "tier2_wait_minutes",
            "tier3_wait_minutes",
            "unpicked_wait_minutes",
            "tier2_elapsed_minutes",
            "tier3_elapsed_minutes",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_target_minutes(self, value):
        if value <= 0:
            raise serializers.ValidationError(
                "Target minutes must be greater than zero."
            )
        return value

    def validate_at_risk_minutes(self, value):
        if value is None:
            return value
        if value <= 0:
            raise serializers.ValidationError(
                "At-risk minutes must be greater than zero."
            )
        return value

    def _validate_positive_wait(self, value, field_name):
        if value is not None and value <= 0:
            raise serializers.ValidationError(
                f"{field_name.replace('_', ' ').capitalize()} "
                "must be greater than zero."
            )
        return value

    def validate_tier2_wait_minutes(self, value):
        return self._validate_positive_wait(value, "tier2_wait_minutes")

    def validate_tier3_wait_minutes(self, value):
        return self._validate_positive_wait(value, "tier3_wait_minutes")

    def validate_unpicked_wait_minutes(self, value):
        return self._validate_positive_wait(value, "unpicked_wait_minutes")

    def validate_tier2_elapsed_minutes(self, value):
        return self._validate_positive_wait(value, "tier2_elapsed_minutes")

    def validate_tier3_elapsed_minutes(self, value):
        return self._validate_positive_wait(value, "tier3_elapsed_minutes")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        target_minutes = attrs.get(
            "target_minutes",
            getattr(self.instance, "target_minutes", None),
        )
        at_risk_minutes = attrs.get(
            "at_risk_minutes",
            getattr(self.instance, "at_risk_minutes", None),
        )
        if (
            at_risk_minutes is not None
            and target_minutes is not None
            and at_risk_minutes >= target_minutes
        ):
            field = (
                "at_risk_minutes"
                if "at_risk_minutes" in attrs
                else "target_minutes"
            )
            raise serializers.ValidationError(
                {
                    field: (
                        "At-risk minutes must be less than the target "
                        f"minutes ({target_minutes})."
                    )
                }
            )
        tier2_wait_minutes = attrs.get(
            "tier2_wait_minutes",
            getattr(self.instance, "tier2_wait_minutes", None),
        )
        tier3_wait_minutes = attrs.get(
            "tier3_wait_minutes",
            getattr(self.instance, "tier3_wait_minutes", None),
        )
        if tier3_wait_minutes is not None and tier2_wait_minutes is None:
            raise serializers.ValidationError(
                {
                    "tier2_wait_minutes": (
                        "Configure Tier 2 before enabling Tier 3; Tier 3 "
                        "waits from the recorded Tier 2 escalation."
                    )
                }
            )
        tier2_elapsed = attrs.get(
            "tier2_elapsed_minutes",
            getattr(self.instance, "tier2_elapsed_minutes", None),
        )
        tier3_elapsed = attrs.get(
            "tier3_elapsed_minutes",
            getattr(self.instance, "tier3_elapsed_minutes", None),
        )
        if tier3_elapsed is not None:
            if tier2_elapsed is None:
                raise serializers.ValidationError(
                    {
                        "tier2_elapsed_minutes": (
                            "Configure Tier 2 before enabling Tier 3."
                        )
                    }
                )
            if tier3_elapsed <= tier2_elapsed:
                raise serializers.ValidationError(
                    {
                        "tier3_elapsed_minutes": (
                            "Tier 3 must come after Tier 2, so it needs "
                            "more minutes."
                        )
                    }
                )
        return attrs
