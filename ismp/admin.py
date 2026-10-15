from django.contrib import admin
from django.utils.html import format_html
from django.urls import reverse

from ismp.models import (
    AppInfo,
    Category,
    Department,
    GeneralFaq,
    LegalLink,
    Notification,
    PopularDepartment,
    Subcategory,
    Campus,
    Incident,
    ServiceCategory,
    ServiceSubcategory,
    Service,
    IncidentAttachment,
    UserProfile,
    UserSession,
)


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
    )

    search_fields = (
        "name",
        "description",
        "department__name",
    )

    list_filter = (
        "category",
        "department",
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
