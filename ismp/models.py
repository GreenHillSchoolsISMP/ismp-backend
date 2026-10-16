
from django.conf import settings
from django.db import models
import uuid


class Department(models.Model):
    name = models.CharField(max_length=150, unique=True)
    description = models.TextField(blank=True)
    # Presentation content for the department. These hold the short label,
    # tagline and "about" copy shown in the UI so the text lives with the
    # rest of the catalogue in the backend instead of in the frontend.
    short_name = models.CharField(max_length=50, blank=True)
    tagline = models.CharField(max_length=200, blank=True)
    about = models.TextField(blank=True)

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


class ServiceSubcategory(models.Model):
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name="service_subcategories",
    )
    name = models.CharField(max_length=150)
    priority = models.CharField(
        max_length=2,
        choices=Subcategory.PRIORITY_CHOICES,
    )
    sla = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["category", "name"],
                name="unique_service_subcategory_per_category",
            )
        ]
        ordering = ["category__name", "name"]
        verbose_name = "Service subcategory"
        verbose_name_plural = "Service subcategories"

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

    # Defines the service-specific form fields shown to the user.
    # Each field can include a key, label, type, required flag and options.
    # Example:
    # [
    #     {
    #         "key": "equipment_needed",
    #         "label": "Equipment needed",
    #         "type": "select",
    #         "required": True,
    #         "options": ["Laptop", "Monitor", "Keyboard"],
    #     }
    # ]
    form_fields = models.JSONField(
        default=list,
        blank=True,
    )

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

    # Soft delete. A non-null timestamp means the incident sits in the bin and
    # can still be restored; it is never destroyed from the user's side.
    deleted_at = models.DateTimeField(null=True, blank=True)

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

    # Department responsible for the request.
    # Nullable to preserve existing tickets and workflows.
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )

    # Campus associated with the request.
    # Nullable until service-request validation is implemented.
    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )

    # Who raised the request. Nullable so anonymous submissions still work.
    requester = models.ForeignKey(
        "auth.User",
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )

    category = models.CharField(max_length=100)
    description = models.TextField()
    reportedBy = models.CharField(max_length=255)

    # Service-specific answers supplied for this request.
    service_details = models.JSONField(
        default=dict,
        blank=True,
    )

    # Soft delete, mirroring `Incident.deleted_at`.
    deleted_at = models.DateTimeField(null=True, blank=True)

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


"""Models backing the profile, settings, notification and bin screens.

Everything the frontend used to keep in `localStorage` (the signed-in user's
profile, their app settings, their notifications and the tickets they moved to
the bin) lives here instead, so the backend is the single source of truth and
the UI simply reads it back.
"""


class UserProfile(models.Model):
    """The signed-in user's profile plus the authentication facts about them.

    Mirrors `UserProfile` in the frontend's `UserContext` and adds the account
    security details the Profile and Settings pages display (two-factor state,
    login alerts, when the password was last changed and when they last signed
    in).
    """

    ROLE_CHOICES = (
        ("Staff", "Staff"),
        ("Teacher", "Teacher"),
        ("Student", "Student"),
        ("Parent", "Parent"),
        ("Administrator", "Administrator"),
    )

    THEME_CHOICES = (
        ("light", "Light"),
        ("dark", "Dark"),
    )

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )

    # ---------------------------------------------------------------- identity
    full_name = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    role = models.CharField(
        max_length=30,
        choices=ROLE_CHOICES,
        default="Staff",
    )
    bio = models.TextField(blank=True)

    campus = models.ForeignKey(
        "Campus",
        on_delete=models.SET_NULL,
        related_name="profiles",
        null=True,
        blank=True,
    )
    department = models.ForeignKey(
        "Department",
        on_delete=models.SET_NULL,
        related_name="profiles",
        null=True,
        blank=True,
    )

    # Profile photo. Stored as text so it can hold an uploaded file path or the
    # data URL the browser produced from the file picker.
    avatar = models.TextField(blank=True)

    # -------------------------------------------------- authentication details
    two_factor = models.BooleanField(default=False)
    login_alerts = models.BooleanField(default=True)
    last_login_at = models.DateTimeField(null=True, blank=True)
    password_changed_at = models.DateTimeField(null=True, blank=True)

    # ------------------------------------------------ notification preferences
    notify_ticket_updates = models.BooleanField(default=True)
    notify_reminders = models.BooleanField(default=True)
    notify_announcements = models.BooleanField(default=True)
    notify_email_digest = models.BooleanField(default=False)

    # -------------------------------------------------------------- appearance
    theme = models.CharField(
        max_length=10,
        choices=THEME_CHOICES,
        default="light",
    )
    reduce_motion = models.BooleanField(default=False)

    class Meta:
        verbose_name = "User profile"
        verbose_name_plural = "User profiles"

    def __str__(self):
        return self.full_name or self.user.get_username()

    @property
    def username(self):
        return self.user.get_username()

    @property
    def email(self):
        return self.user.email


class UserSession(models.Model):
    """A device/browser the user is signed in on, shown in Settings."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sessions",
    )
    device = models.CharField(max_length=120)
    network = models.CharField(max_length=150, blank=True)
    is_current = models.BooleanField(default=False)
    last_active = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "User session"
        verbose_name_plural = "User sessions"
        ordering = ["-is_current", "-last_active"]

    def __str__(self):
        return f"{self.device} ({self.user.get_username()})"


class Notification(models.Model):
    """A notification shown on the Notifications page.

    A row with no `user` is a broadcast (for example a school announcement)
    that every user sees.
    """

    KIND_CHOICES = (
        ("ticket", "Ticket"),
        ("reminder", "Reminder"),
        ("announcement", "Announcement"),
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
    )
    kind = models.CharField(
        max_length=20,
        choices=KIND_CHOICES,
        default="ticket",
    )
    title = models.CharField(max_length=200)
    message = models.TextField(blank=True)
    read = models.BooleanField(default=False)
    # Optional link back to the ticket that produced the notification.
    ticket_number = models.CharField(max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Notification"
        verbose_name_plural = "Notifications"
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class AppInfo(models.Model):
    """Holds the "About the system" facts shown on the Settings page.

    The version, build, support address and legal links used to be constants
    inside `Settings.tsx`; they are editable content now.
    """

    key = models.SlugField(max_length=50, unique=True, default="default")
    application = models.CharField(max_length=100, default="GreenHill ISMP")
    version = models.CharField(max_length=20, default="1.4.0")
    build = models.CharField(max_length=20, default="2026.10.12")
    environment = models.CharField(max_length=40, default="Production")
    support_email = models.EmailField(default="support@greenhill.edu")

    class Meta:
        verbose_name = "App info"
        verbose_name_plural = "App info"

    def __str__(self):
        return f"{self.application} {self.version}"

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(key="default")
        return obj


class LegalLink(models.Model):
    """A link row in the About / legal section of the Settings page."""

    app_info = models.ForeignKey(
        AppInfo,
        on_delete=models.CASCADE,
        related_name="links",
    )
    label = models.CharField(max_length=120)
    description = models.CharField(max_length=200, blank=True)
    url = models.CharField(max_length=300)
    icon = models.CharField(max_length=40, blank=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "Legal link"
        verbose_name_plural = "Legal links"
        ordering = ["position", "id"]

    def __str__(self):
        return self.label


class GeneralFaq(models.Model):
    """The "popular"/general FAQs that are not tied to one department."""

    question = models.CharField(max_length=300, unique=True)
    answer = models.TextField()
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "General FAQ"
        verbose_name_plural = "General FAQs"
        ordering = ["position", "id"]

    def __str__(self):
        return self.question


class PopularDepartment(models.Model):
    """Departments highlighted in the "Popular Category" row of the UI."""

    department = models.OneToOneField(
        "Department",
        on_delete=models.CASCADE,
        related_name="popular_entry",
    )
    position = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "Popular department"
        verbose_name_plural = "Popular departments"
        ordering = ["position", "id"]

    def __str__(self):
        return self.department.name
