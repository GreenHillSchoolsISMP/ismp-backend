
from django.urls import path

from ismp.views import (
    CampusListView,
    CategoryListView,
    DepartmentListView,
    IncidentHistoryView,
    IncidentSubmissionView,
    SubcategoryListView,
    download_incident_attachment,
    incident_details,
)

from . import views

urlpatterns = [
    path(
        "departments/",
        DepartmentListView.as_view(),
        name="department-list",
    ),

    path(
        "categories/",
        CategoryListView.as_view(),
        name="category-list",
    ),

    path(
        "categories/<int:category_id>/subcategories/",
        SubcategoryListView.as_view(),
        name="subcategory-list",
    ),
    path(
        "campuses/",
        CampusListView.as_view(),
        name="campus-list",
    ),

    path(
        "incidents/",
        IncidentSubmissionView.as_view(),
        name="incident-submit",
    ),

    path(
        "incidents/history/",
        IncidentHistoryView.as_view(),
        name="incident-history",
    ),
    path(
        "incidents/<str:ticket_number>/",
        incident_details,
        name="incident-details",
    ),
    path(
        "incident-attachments/<int:attachment_id>/download/",
        download_incident_attachment,
        name="incident-attachment-download",
    ),

    path(
        "tickets/track/<str:ticket_number>/",
        views.track_ticket,
        name="track-ticket",
    ),

    path(
        "services/",
        views.create_service,
        name="create-service",
    ),

    path(
        "help/<str:key>/",
        views.help_info,
        name="help-info",
    ),

    path(
        "faqs/",
        views.department_faqs,
        name="department-faqs",
    ),
]
