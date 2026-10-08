from django.urls import path
from ismp.views import CategoryListView, SubcategoryListView, IncidentSubmissionView

from . import views


urlpatterns = [
    path(
        "categories/",
        CategoryListView.as_view(),
        name="category-list"
    ),

     path(
        "categories/<int:category_id>/subcategories/",
        SubcategoryListView.as_view(),
        name="subcategory-list"
    ),

    path(
    "incidents/",
    IncidentSubmissionView.as_view(),
    name="incident-submit"
),
]






urlpatterns = [
    path('tickets/track/<str:ticket_number>/', views.track_ticket, name='track-ticket'),
    path('incidents/', views.create_incident, name='create-incident'),
    path('services/', views.create_service, name='create-service'),
]