from django.db import models


class Category(models.Model):
    name = models.CharField(
        max_length=100,
        unique=True
    )

    description = models.TextField(
        blank=True
    )

    def __str__(self):
        return self.name


class Subcategory(models.Model):

    PRIORITY_CHOICES = (
        ("P1", "P1 - Critical"),
        ("P2", "P2 - High"),
        ("P3", "P3 - Medium"),
        ("P4", "P4 - Low"),
    )

    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name="subcategories"
    )

    name = models.CharField(
        max_length=150
    )

    priority = models.CharField(
        max_length=2,
        choices=PRIORITY_CHOICES
    )

    sla = models.CharField(
        max_length=100
    )

    description = models.TextField(
        blank=True
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["category", "name"],
                name="unique_subcategory_per_category"
            )
        ]

    def __str__(self):
        return f"{self.category.name} - {self.name}"


class Campus(models.Model):
    name = models.CharField(
        max_length=100,
        unique=True
    )

    location = models.CharField(
        max_length=150,
        blank=True
    )

    def __str__(self):
        return self.name