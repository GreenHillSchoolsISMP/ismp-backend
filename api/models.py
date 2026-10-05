from django.db import models


class Campus(models.Model):
    campus_name = models.CharField(max_length=100)
    location = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return self.campus_name


class User(models.Model):
    USER_TYPE_CHOICES = [
        ("STAFF", "Staff"),
        ("SERVICE_TEAM", "Service Team"),
        ("ADMIN", "Admin"),
        ("STUDENT", "Student"),
    ]

    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    email = models.EmailField(unique=True)
    user_type = models.CharField(
        max_length=20,
        choices=USER_TYPE_CHOICES
    )
    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="users"
    )

    def __str__(self):
        return f"{self.first_name} {self.last_name}"


class Department(models.Model):
    department_name = models.CharField(
        max_length=100,
        unique=True
    )

    def __str__(self):
        return self.department_name


class IncidentCategory(models.Model):
    PRIORITY_CHOICES = [
        ("P1", "P1 - Critical"),
        ("P2", "P2 - High"),
        ("P3", "P3 - Medium"),
        ("P4", "P4 - Low"),
    ]

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="incident_categories",
        null=True,
        blank=True
    )
    category_name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    priority = models.CharField(
        max_length=2,
        choices=PRIORITY_CHOICES,
        null=True,
        blank=True
    )
    target_resolution_sla = models.CharField(
        max_length=100,
        blank=True
    )

    class Meta:
        unique_together = ("department", "category_name")

    def __str__(self):
        return self.category_name


class Service(models.Model):
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="service_catalogue",
        null=True,
        blank=True
    )
    service_name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    approval_required = models.CharField(max_length=200, blank=True)
    fulfillment_target = models.CharField(max_length=100)
    requires_procurement = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.service_name


class Incident(models.Model):
    category = models.ForeignKey(
        IncidentCategory,
        on_delete=models.PROTECT,
        related_name="incidents"
    )
    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="incidents"
    )
    reporter = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="reported_incidents",
        null=True,
        blank=True
    )
    description = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Incident #{self.id}"


class ServiceRequest(models.Model):
    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name="service_requests"
    )
    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="service_requests"
    )
    requester = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="service_requests"
    )
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Service Request #{self.id}"