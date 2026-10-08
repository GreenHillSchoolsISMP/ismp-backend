from django.contrib import admin

# Register your models here.
from ismp.models import (
    Category,
    Subcategory,
    Campus,
    Incident,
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