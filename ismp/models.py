
from django.db import models
import uuid


class Department(models.Model):
    name = models.CharField(max_length=150, unique=True)
    description = models.TextField(blank=True)

    class Meta:
        verbose_name = "Department"
        verbose_name_plural = "Departments"
        ordering = ["name"]

    def __str__(self):
        return self.name


class Category(models.Model):
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="categories",
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["department", "name"],
                name="unique_category_per_department",
            )
        ]
        verbose_name = "Category"
        verbose_name_plural = "Categories"

    def __str__(self):
        if self.department_id:
            return f"{self.department.name} - {self.name}"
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
        related_name="subcategories",
    )
    name = models.CharField(max_length=150)
    priority = models.CharField(
        max_length=2,
        choices=PRIORITY_CHOICES,
    )
    sla = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["category", "name"],
                name="unique_subcategory_per_category",
            )
        ]
        verbose_name = "Subcategory"
        verbose_name_plural = "Subcategories"

    def __str__(self):
        return f"{self.category.name} - {self.name}"


class ServiceCategory(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)

    class Meta:
        verbose_name = "Service Category"
        verbose_name_plural = "Service Categories"
        ordering = ["name"]

    def __str__(self):
        return self.name


class Service(models.Model):
    name = models.CharField(max_length=150)
    description = models.TextField()

    category = models.ForeignKey(
        ServiceCategory,
        on_delete=models.PROTECT,
        related_name="services",
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="services",
    )

    approval_person = models.CharField(max_length=150)
    fulfilment_target = models.CharField(max_length=100)

    requirements = models.TextField(blank=True)
    eligibility = models.TextField(blank=True)
    requires_purchase = models.BooleanField(default=False)

    class Meta:
        verbose_name = "Service"
        verbose_name_plural = "Services"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["department", "name"],
                name="unique_service_name_per_department",
            )
        ]

    def __str__(self):
        return self.name


class Campus(models.Model):
    name = models.CharField(max_length=100, unique=True)
    location = models.CharField(max_length=150, blank=True)

    class Meta:
        verbose_name = "Campus"
        verbose_name_plural = "Campuses"

    def __str__(self):
        return self.name


class Incident(models.Model):
    STATUS_CHOICES = (
        ("OPEN", "Open"),
        ("IN_PROGRESS", "In Progress"),
        ("PENDING", "Pending"),
        ("RESOLVED", "Resolved"),
        ("CLOSED", "Closed"),
    )

    requester = models.ForeignKey(
        "auth.User",
        on_delete=models.PROTECT,
        related_name="incidents",
        null=True,
        blank=True,
    )
    reporter_name = models.CharField(max_length=150, blank=True)
    reporter_email = models.EmailField(blank=True)
    reporter_phone = models.CharField(max_length=30, blank=True)

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="incidents",
        null=True,
        blank=True,
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name="incidents",
    )
    subcategory = models.ForeignKey(
        Subcategory,
        on_delete=models.PROTECT,
        related_name="incidents",
    )
    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="incidents",
    )

    title = models.CharField(max_length=200)
    location = models.CharField(max_length=200)
    required_by = models.DateTimeField(null=True, blank=True)
    description = models.TextField()

    priority = models.CharField(
        max_length=2,
        choices=Subcategory.PRIORITY_CHOICES,
    )
    sla = models.CharField(max_length=100)
    ticket_number = models.CharField(max_length=30, unique=True)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="OPEN",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Incident"
        verbose_name_plural = "Incidents"

    def __str__(self):
        return self.ticket_number


def incident_attachment_upload_to(instance, filename):
    extension = filename.rsplit(".", 1)[-1].lower()
    return f"incident-evidence/{uuid.uuid4().hex}.{extension}"


class IncidentAttachment(models.Model):
    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    file = models.FileField(upload_to=incident_attachment_upload_to)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100)
    size = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Incident attachment"
        verbose_name_plural = "Incident attachments"

    def __str__(self):
        return self.original_name


class Ticket(models.Model):
    TYPE_CHOICES = (
        ("INCIDENT", "Incident"),
        ("SERVICE", "Service"),
    )

    STATUS_CHOICES = (
        ("OPEN", "Open"),
        ("IN_PROGRESS", "In Progress"),
        ("RESOLVED", "Resolved"),
    )

    ticketNumber = models.CharField(
        max_length=50,
        unique=True,
        blank=True,
    )
    ticket_type = models.CharField(
        max_length=20,
        choices=TYPE_CHOICES,
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="OPEN",
    )

    # Optional link to the selected catalogue service.
    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )

    category = models.CharField(max_length=100)
    description = models.TextField()
    reportedBy = models.CharField(max_length=255)
    createdAt = models.DateTimeField(auto_now_add=True)
    updatedAt = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.ticketNumber:
            prefix = (
                "INC"
                if self.ticket_type == "INCIDENT"
                else "SRV"
            )
            unique_id = uuid.uuid4().hex.upper()
            self.ticketNumber = f"{prefix}-{unique_id}"

        super().save(*args, **kwargs)

    def __str__(self):
        return self.ticketNumber
