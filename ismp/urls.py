from django.urls import path

from ismp.views import CategoryListView, SubcategoryListView, IncidentSubmissionView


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