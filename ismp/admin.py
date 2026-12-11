from datetime import timedelta

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from ismp.audit import (
    PENDING_PARTS,
    record_field_edits,
    record_status_change,
    record_status_history_started,
    record_ticket_created,
    validate_status_transition_reason,
)
from ismp.campus_queue import ROLE_OFFICER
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
    LegalLink,
    Notification,
    PopularDepartment,
    ResolverAvailability,
    Service,
    ServiceCategory,
    ServiceRequest,
    ServiceRequestAttachment,
    ServiceCertificate,
    CertificateSignature,
    ServiceSubcategory,
    SLATarget,
    Subcategory,
    UserProfile,
    UserSession,
)
from ismp.ticket_closure import mark_closed
from ismp.ticket_closure_info import CLOSED
from ismp.ticket_status import KIND_INCIDENT, notify_requester


class IncidentAdminForm(forms.ModelForm):
    hold_reason = forms.CharField(
        required=False,
        max_length=1000,
        strip=True,
        help_text="Required when changing the status to Pending Parts.",
    )

    class Meta:
        model = Incident
        fields = "__all__"

    def clean(self):
        cleaned_data = super().clean()
        new_status = cleaned_data.get("status")
        old_status = self.instance.status
        reason = cleaned_data.get("hold_reason", "")
        try:
            cleaned_data["hold_reason"] = validate_status_transition_reason(
                old_status,
                new_status,
                reason,
            )
        except ValueError as error:
            self.add_error("hold_reason", ValidationError(str(error)))
        return cleaned_data


class IncidentAttachmentInline(admin.TabularInline):
    model = IncidentAttachment
    extra = 0
    fields = (
        "original_name",
        "content_type",
        "size",
        "created_at",
        "download_link",
    )
    readonly_fields = fields

    @admin.display(description="Evidence")
    def download_link(self, attachment):
        url = reverse(
            "incident-attachment-download",
            args=[attachment.pk],
        )
        return format_html('<a href="{}">Download evidence</a>', url)


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "short_name",
        "tagline",
        "assignment_method",
    )

    search_fields = (
        "name",
        "short_name",
        "tagline",
    )


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "description",
    )


@admin.register(Subcategory)
class SubcategoryAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "category",
        "priority",
        "sla",
    )


@admin.register(ServiceSubcategory)
class ServiceSubcategoryAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "category",
    )
    search_fields = (
        "name",
        "category__name",
    )


@admin.register(Campus)
class CampusAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "location",
    )


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):
    form = IncidentAdminForm
    inlines = [IncidentAttachmentInline]

    list_display = (
        "ticket_number",
        "title",
        "category",
        "subcategory",
        "campus",
        "priority",
        "status",
        "created_at",
    )

    search_fields = (
        "ticket_number",
        "title",
    )

    list_filter = (
        "status",
        "priority",
        "category",
        "campus",
    )

    def save_model(self, request, obj, form, change):
        with transaction.atomic():
            previous = None
            if change:
                previous = Incident.objects.select_for_update().get(pk=obj.pk)

            now = timezone.now()
            if previous is not None:
                assignment_changed = (
                    obj.assigned_to_id != previous.assigned_to_id
                )
                acceptance_changed = obj.accepted_at != previous.accepted_at
                status_changed = obj.status != previous.status
                sla_changed = (
                    obj.category_id != previous.category_id
                    or obj.priority != previous.priority
                    or obj.sla_due_at != previous.sla_due_at
                )

                if assignment_changed:
                    obj.accepted_at = None
                    obj.unpicked_since = now
                    obj.unpicked_episode = previous.unpicked_episode + 1
                    obj.sla_escalation_episode = (
                        previous.sla_escalation_episode + 1
                    )
                elif acceptance_changed:
                    obj.unpicked_since = (
                        None if obj.accepted_at is not None else now
                    )
                    obj.unpicked_episode = previous.unpicked_episode + 1

                if obj.status in {"RESOLVED", "CLOSED"} and status_changed:
                    obj.unpicked_since = None
                    obj.unpicked_episode = max(
                        obj.unpicked_episode,
                        previous.unpicked_episode + 1,
                    )
                    if obj.status == "RESOLVED":
                        obj.resolved_at = now
                elif (
                    previous.status in {"RESOLVED", "CLOSED"}
                    and status_changed
                ):
                    obj.resolved_at = None
                    target = SLATarget.objects.filter(
                        category_id=obj.category_id,
                        priority=obj.priority,
                        is_active=True,
                    ).first()
                    obj.sla_due_at = (
                        now + timedelta(minutes=target.target_minutes)
                        if target is not None
                        else None
                    )
                    obj.sla_breach_at = None
                    obj.sla_escalation_episode = max(
                        obj.sla_escalation_episode,
                        previous.sla_escalation_episode + 1,
                    )
                    if obj.assigned_to_id is None or obj.accepted_at is None:
                        obj.unpicked_since = now
                        obj.unpicked_episode = max(
                            obj.unpicked_episode,
                            previous.unpicked_episode + 1,
                        )

                if sla_changed:
                    if (
                        obj.category_id != previous.category_id
                        or obj.priority != previous.priority
                    ):
                        target = SLATarget.objects.filter(
                            category_id=obj.category_id,
                            priority=obj.priority,
                            is_active=True,
                        ).first()
                        obj.sla_due_at = (
                            now + timedelta(minutes=target.target_minutes)
                            if target is not None
                            else None
                        )
                    obj.sla_breach_at = None
                    obj.sla_escalation_episode = max(
                        obj.sla_escalation_episode,
                        previous.sla_escalation_episode + 1,
                    )

            # Closing goes through the shared writer, so the status and
            # closed_at are always written together, whatever closed it.
            if obj.status == CLOSED and (
                previous is None or previous.status != CLOSED
            ):
                mark_closed(obj, now=now)

            super().save_model(request, obj, form, change)
            if change:
                record_field_edits(
                    "incident",
                    obj,
                    request.user,
                    previous,
                    [
                        name
                        for name in getattr(form, "changed_data", [])
                        if name not in {"status", "hold_reason"}
                    ],
                    reason="Edited in the Django admin",
                )
            if not change:
                record_ticket_created(
                    "incident",
                    obj,
                    actor=request.user,
                    reason="Created in the Django admin",
                )
                if obj.status == PENDING_PARTS:
                    initial_status = Incident._meta.get_field(
                        "status"
                    ).get_default()
                    record_status_history_started(
                        "incident",
                        obj,
                        initial_status=initial_status,
                    )
                    record_status_change(
                        "incident",
                        obj,
                        request.user,
                        initial_status,
                        obj.status,
                        obj.created_at,
                        requester_visible_reason=form.cleaned_data[
                            "hold_reason"
                        ],
                    )
                    notify_requester(
                        KIND_INCIDENT,
                        obj,
                        obj.status,
                        obj.resolution_summary,
                        transition_at=obj.created_at,
                    )
                else:
                    record_status_history_started("incident", obj)
            elif previous.status != obj.status:
                record_status_change(
                    "incident",
                    obj,
                    request.user,
                    previous.status,
                    obj.status,
                    obj.updated_at,
                    requester_visible_reason=form.cleaned_data.get(
                        "hold_reason", ""
                    ),
                )
                notify_requester(
                    KIND_INCIDENT,
                    obj,
                    obj.status,
                    obj.resolution_summary,
                    transition_at=obj.updated_at,
                )


class ServiceRequestAttachmentInline(admin.TabularInline):
    model = ServiceRequestAttachment
    extra = 0
    can_delete = False
    fields = (
        "original_name",
        "content_type",
        "size",
        "created_at",
        "download_link",
    )
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="Evidence")
    def download_link(self, attachment):
        if not attachment.pk:
            return "-"
        url = reverse(
            "service-request-attachment-download",
            args=[attachment.pk],
        )
        return format_html('<a href="{}">Download evidence</a>', url)

@admin.register(DepartmentFaq)
class DepartmentFaqAdmin(admin.ModelAdmin):
    list_display = ("department", "question", "position", "is_active")
    list_filter = ("department", "is_active")
    search_fields = ("question", "answer")
    
@admin.register(ServiceRequest)
class ServiceRequestAdmin(admin.ModelAdmin):
    inlines = [ServiceRequestAttachmentInline]

    def save_model(self, request, obj, form, change):
        # Restart the unpicked clock the way claiming and accepting do, so
        # an edit here cannot leave a stale or missing escalation clock.
        previous = (
            ServiceRequest.objects.filter(pk=obj.pk).first() if change else None
        )
        if previous is not None and obj.ticket_type == "SERVICE":
            now = timezone.now()
            closed = {"RESOLVED", "CLOSED"}
            if obj.assigned_to_id != previous.assigned_to_id:
                obj.accepted_at = None
                obj.unpicked_since = now
                obj.unpicked_episode = previous.unpicked_episode + 1
            elif obj.accepted_at != previous.accepted_at:
                obj.unpicked_since = None if obj.accepted_at is not None else now
                obj.unpicked_episode = previous.unpicked_episode + 1
            if obj.status != previous.status:
                if obj.status in closed:
                    obj.unpicked_since = None
                elif previous.status in closed and (
                    obj.assigned_to_id is None or obj.accepted_at is None
                ):
                    obj.unpicked_since = now
                    obj.unpicked_episode = max(
                        obj.unpicked_episode, previous.unpicked_episode + 1
                    )
        super().save_model(request, obj, form, change)

    list_display = (
        "ticketNumber",
        "ticket_type",
        "title",
        "category",
        "service",
        "department",
        "campus",
        "urgency",
        "status",
        "createdAt",
    )

    list_filter = (
        "ticket_type",
        "status",
        "urgency",
        "department",
        "campus",
        "createdAt",
    )

    search_fields = (
        "ticketNumber",
        "title",
        "description",
        "reportedBy",
    )

    # The API owns ticket numbers, timestamps and triage state, so the admin
    # is view-only to keep the two sources of truth from drifting.
    readonly_fields = (
        "ticketNumber",
        "ticket_type",
        "status",
        "service",
        "department",
        "campus",
        "required_by",
        "requester",
        "category",
        "description",
        "reportedBy",
        "title",
        "service_location",
        "urgency",
        "business_justification",
        "service_details",
        "idempotency_key",
        "request_fingerprint",
        "deleted_at",
        "createdAt",
        "updatedAt",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    actions = ("resolve_with_certificate",)

    @admin.action(
        description="Mark RESOLVED and issue the completion certificate",
        permissions=["view"],
    )
    def resolve_with_certificate(self, request, queryset):
        """Resolve from the admin, exactly as the officer's Resolve action does.

        The status change, the requester's notice and the completion
        certificate all come from the shared writer, so the admin cannot
        resolve a request without issuing its certificate.
        """

        from ismp.certificates import TRIGGER_RESOLVED
        from ismp.ticket_status import KIND_SERVICE, apply_status_transition

        resolved, skipped = 0, 0
        for ticket in queryset.filter(ticket_type="SERVICE"):
            if ticket.status == "RESOLVED":
                skipped += 1
                continue
            conflict = apply_status_transition(
                request.user,
                KIND_SERVICE,
                ticket,
                ticket.status,
                "RESOLVED",
                "Resolved from the Django admin.",
                certificate_trigger=TRIGGER_RESOLVED,
            )
            if conflict is None:
                resolved += 1
            else:
                skipped += 1

        if resolved:
            self.message_user(
                request,
                f"{resolved} request(s) marked RESOLVED. A completion "
                "certificate was issued for each.",
                messages.SUCCESS,
            )
        if skipped:
            self.message_user(
                request,
                f"{skipped} request(s) were left alone: already resolved, or "
                "not a service request.",
                messages.WARNING,
            )


@admin.register(ServiceCategory)
class ServiceCategoryAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "description",
    )

    search_fields = (
        "name",
        "description",
    )


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "category",
        "department",
        "approval_person",
        "fulfilment_target",
        "is_active",
    )

    search_fields = (
        "name",
        "description",
        "department__name",
    )

    list_filter = (
        "category",
        "department",
        "is_active",
    )

# ---------------------------------------------------------------------------
# Profile, settings, notifications and app content
# ---------------------------------------------------------------------------


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = (
        "full_name",
        "username",
        "role",
        "campus",
        "department",
        "two_factor",
        "is_away",
        "away_until",
    )

    search_fields = (
        "full_name",
        "user__username",
        "user__email",
        "phone",
    )

    list_filter = (
        "role",
        "two_factor",
        "login_alerts",
        "is_away",
        "campus",
        "department",
    )


@admin.register(UserSession)
class UserSessionAdmin(admin.ModelAdmin):
    list_display = (
        "device",
        "user",
        "network",
        "is_current",
        "last_active",
    )

    list_filter = ("is_current",)


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "kind",
        "user",
        "read",
        "ticket_number",
        "created_at",
    )

    list_filter = ("kind", "read")

    search_fields = ("title", "message", "ticket_number")


class LegalLinkInline(admin.TabularInline):
    model = LegalLink
    extra = 0


@admin.register(AppInfo)
class AppInfoAdmin(admin.ModelAdmin):
    list_display = (
        "application",
        "version",
        "build",
        "environment",
        "support_email",
    )

    inlines = [LegalLinkInline]


@admin.register(GeneralFaq)
class GeneralFaqAdmin(admin.ModelAdmin):
    list_display = ("question", "position")

    search_fields = ("question", "answer")


@admin.register(PopularDepartment)
class PopularDepartmentAdmin(admin.ModelAdmin):
    list_display = ("department", "position")

@admin.register(ResolverAvailability)
class ResolverAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("user", "is_available", "ticket_cap", "updated_at")
    list_filter = ("is_available",)
    search_fields = ("user__username", "user__profile__full_name")
    list_select_related = ("user",)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        # Only Action Officers can be given availability settings.
        if db_field.name == "user":
         
            kwargs["queryset"] = get_user_model().objects.filter(
                profile__role=ROLE_OFFICER,
                is_active=True,
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

@admin.register(IncidentTitleOption)
class IncidentTitleOptionAdmin(admin.ModelAdmin):
    list_display = ("title", "subcategory", "sort_order", "is_active")
    list_filter = ("subcategory__category__department", "is_active")
    search_fields = ("title", "subcategory__name")
    list_editable = ("sort_order", "is_active")


class CertificateSignatureInline(admin.TabularInline):
    model = CertificateSignature
    extra = 0
    can_delete = False
    fields = (
        "role",
        "signed_name",
        "signer_role",
        "method",
        "signed_at",
        "signed_from",
        "content_hash",
    )
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="Signed from")
    def signed_from(self, signature):
        return signature.ip_address or "-"


@admin.register(ServiceCertificate)
class ServiceCertificateAdmin(admin.ModelAdmin):
    """Read-only: the workflow writes certificates, not the admin."""

    inlines = [CertificateSignatureInline]

    list_display = (
        "certificate_no",
        "request_number",
        "status",
        "officer",
        "approved_at",
        "public_enabled",
        "reopened_after_approval",
        "created_at",
    )

    list_filter = (
        "status",
        "public_enabled",
        "reopened_after_approval",
        "created_at",
    )

    search_fields = (
        "certificate_no",
        "request_number",
        "nature_of_work",
        "requested_by",
    )

    readonly_fields = (
        "certificate_no",
        "service_request",
        "status",
        "officer",
        "public_token",
        "public_enabled",
        "request_number",
        "department_name",
        "campus_name",
        "location",
        "nature_of_work",
        "requested_by",
        "requested_on",
        "work_started_at",
        "work_completed_at",
        "work_done",
        "review_comment",
        "review_result",
        "content_hash",
        "approved_at",
        "reopened_after_approval",
        "reopened_at",
        "created_at",
        "updated_at",
        "altered_since_signing",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Altered since signing")
    def altered_since_signing(self, certificate):
        from ismp.certificates import is_altered

        return is_altered(certificate)


from ismp.models import School  # noqa: E402


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    list_display = ("name", "campus", "is_active")
    list_filter = ("campus", "is_active")
    search_fields = ("name",)
