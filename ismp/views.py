from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.models import Category, Subcategory
from ismp.serializers import CategorySerializer, SubcategorySerializer


class CategoryListView(APIView):

    def get(self, request):

        categories = Category.objects.all()

        serializer = CategorySerializer(
            categories,
            many=True
        )

        return Response(serializer.data)


class SubcategoryListView(APIView):

    def get(self, request, category_id):

        subcategories = Subcategory.objects.filter(
            category_id=category_id
        )

        serializer = SubcategorySerializer(
            subcategories,
            many=True
        )

        return Response(serializer.data)