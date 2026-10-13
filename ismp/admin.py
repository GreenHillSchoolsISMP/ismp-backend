
from django.contrib import admin

from ismp.models import (
    Category,
    Subcategory,
    Campus,
    Incident,
    ServiceCategory,
    Service,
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


@admin.register(Campus)
class CampusAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "location",
    )


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):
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
