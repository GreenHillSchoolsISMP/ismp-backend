from django.contrib import admin
from django.utils.html import format_html
from django.urls import reverse

from ismp.models import (
    Category,
    Subcategory,
    Campus,
    Incident,
    ServiceCategory,
    Service,
    IncidentAttachment,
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