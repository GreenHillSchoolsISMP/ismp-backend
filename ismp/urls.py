from django.urls import path

from ismp.views import CategoryListView, SubcategoryListView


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
]