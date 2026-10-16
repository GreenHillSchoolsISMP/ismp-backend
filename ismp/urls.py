
from django.urls import path

from ismp.views import (
    CampusListView,
    CategoryDetailView,
    CategoryListView,
    DepartmentDetailView,
    DepartmentListView,
    IncidentHistoryView,
    IncidentSubmissionView,
    ServiceCategoryDetailView,
    ServiceCategoryListView,
    ServiceSubcategoryDetailView,
    ServiceSubcategoryListView,
    SubcategoryDetailView,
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
        "departments/<int:pk>/",
        DepartmentDetailView.as_view(),
        name="department-detail",
    ),

    path(
        "service-categories/",
        ServiceCategoryListView.as_view(),
        name="service-category-list",
    ),

    path(
        "service-categories/<int:pk>/",
        ServiceCategoryDetailView.as_view(),
        name="service-category-detail",
    ),

    path(
        "categories/",
        CategoryListView.as_view(),
        name="category-list",
    ),

    path(
        "categories/<int:pk>/",
        CategoryDetailView.as_view(),
        name="category-detail",
    ),

    path(
        "categories/<int:category_id>/subcategories/",
        SubcategoryListView.as_view(),
        name="subcategory-list",
    ),
    path(
        "categories/<int:category_id>/service-subcategories/",
        ServiceSubcategoryListView.as_view(),
        name="service-subcategory-list",
    ),
    path(
        "service-subcategories/<int:pk>/",
        ServiceSubcategoryDetailView.as_view(),
        name="service-subcategory-detail",
    ),
    path(
        "subcategories/<int:pk>/",
        SubcategoryDetailView.as_view(),
        name="subcategory-detail",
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
        "services/<int:pk>/",
        views.service_details,
        name="service-details",
    ),


    path(
        "help/<str:key>/",
        views.help_info,
        name="help-info",
    ),

    path(
        "help/",
        views.help_content_list,
        name="help-content-list",
    ),

    path(
        "faqs/",
        views.department_faqs,
        name="department-faqs",
    ),

    path(
        "faqs/popular/",
        views.GeneralFaqListView.as_view(),
        name="general-faq-list",
    ),

    path(
        "departments/popular/",
        views.PopularDepartmentListView.as_view(),
        name="popular-department-list",
    ),

    path(
        "departments/<int:pk>/subcategories/",
        views.DepartmentSubcategoryListView.as_view(),
        name="department-subcategory-list",
    ),

    path(
        "profile/",
        views.ProfileView.as_view(),
        name="profile-detail",
    ),

    path(
        "profile/settings/",
        views.ProfileSettingsView.as_view(),
        name="profile-settings",
    ),

    path(
        "profile/password/",
        views.ProfilePasswordView.as_view(),
        name="profile-password",
    ),

    path(
        "profile/sessions/",
        views.ProfileSessionListView.as_view(),
        name="profile-session-list",
    ),

    path(
        "profile/sessions/<int:pk>/",
        views.ProfileSessionRevokeView.as_view(),
        name="profile-session-revoke",
    ),

    path(
        "notifications/",
        views.NotificationListView.as_view(),
        name="notification-list",
    ),

    path(
        "notifications/read-all/",
        views.NotificationReadAllView.as_view(),
        name="notification-read-all",
    ),

    path(
        "notifications/clear/",
        views.NotificationClearView.as_view(),
        name="notification-clear",
    ),

    path(
        "notifications/<int:pk>/read/",
        views.NotificationReadView.as_view(),
        name="notification-read",
    ),

    path(
        "app-info/",
        views.AppInfoView.as_view(),
        name="app-info",
    ),

    path(
        "tickets/",
        views.MyTicketListView.as_view(),
        name="my-ticket-list",
    ),

    path(
        "tickets/bin/",
        views.BinTicketListView.as_view(),
        name="bin-ticket-list",
    ),

    path(
        "tickets/<str:ticket_number>/<str:action>/",
        views.TicketBinActionView.as_view(),
        name="ticket-bin-action",
    ),
]
