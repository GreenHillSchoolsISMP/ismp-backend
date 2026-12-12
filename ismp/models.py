
import re
import uuid
from datetime import date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone


class Department(models.Model):
    ASSIGNMENT_METHOD_LEAST_LOADED = "LEAST_LOADED"
    ASSIGNMENT_METHOD_ROUND_ROBIN = "ROUND_ROBIN"
    ASSIGNMENT_METHOD_CHOICES = (
        (ASSIGNMENT_METHOD_LEAST_LOADED, "Least loaded"),
        (ASSIGNMENT_METHOD_ROUND_ROBIN, "Round robin"),
    )

    name = models.CharField(max_length=150, unique=True)
    description = models.TextField(blank=True)
    short_name = models.CharField(max_length=50, blank=True)
    tagline = models.CharField(max_length=200, blank=True)
    about = models.TextField(blank=True)
    # The picture on the department's card. A plain file field (checked as an
    # image in the serializer) so no image library is needed.
    image = models.FileField(
        upload_to="department_images/",
        blank=True,
        null=True,
    )
    # Where the department's card appears. A department kept only for its FAQs
    # turns both off. Existing departments stay in both flows.
    offers_incidents = models.BooleanField(default=True)
    offers_services = models.BooleanField(default=True)
    assignment_method = models.CharField(
        max_length=20,
        choices=ASSIGNMENT_METHOD_CHOICES,
        default=ASSIGNMENT_METHOD_LEAST_LOADED,
    )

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
    is_active = models.BooleanField(default=True)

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
    """A main category in the independent service catalogue."""

    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    department = models.ForeignKey(
        "Department",
        on_delete=models.PROTECT,
        related_name="service_categories",
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = "Service Category"
        verbose_name_plural = "Service Categories"
        ordering = ["name"]

    def __str__(self):
        return self.name


class ServiceSubcategory(models.Model):
    """
    A grouping beneath a main service category.

    The legacy incident-category relationship is retained for
    backward compatibility with existing API functionality.
    """

    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name="service_subcategories",
        null=True,
        blank=True,
    )
    service_category = models.ForeignKey(
        ServiceCategory,
        on_delete=models.PROTECT,
        related_name="subcategories",
        null=True,
        blank=True,
    )

    name = models.CharField(max_length=150)
    priority = models.CharField(
        max_length=2,
        choices=Subcategory.PRIORITY_CHOICES,
        blank=True,
        default="",
    )
    sla = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )
    description = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["category", "name"],
                name="unique_service_subcategory_per_category",
            ),
            models.UniqueConstraint(
                fields=["service_category", "name"],
                name="unique_subcategory_per_service_category",
            ),
        ]
        ordering = ["service_category__name", "name"]
        verbose_name = "Service subcategory"
        verbose_name_plural = "Service subcategories"

    def __str__(self):
        if self.service_category_id:
            return f"{self.service_category.name} - {self.name}"
        if self.category_id:
            return f"{self.category.name} - {self.name}"
        return self.name


class Service(models.Model):
    name = models.CharField(max_length=150)
    description = models.TextField()

    category = models.ForeignKey(
        ServiceCategory,
        on_delete=models.PROTECT,
        related_name="services",
        null=True,
        blank=True,
    )
    service_subcategory = models.ForeignKey(
        ServiceSubcategory,
        on_delete=models.PROTECT,
        related_name="services",
        null=True,
        blank=True,
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="services",
    )

    approval_person = models.CharField(max_length=150)
    fulfilment_target = models.CharField(max_length=100)
    advance_notice = models.CharField(max_length=100, blank=True)
    requirements = models.TextField(blank=True)
    eligibility = models.TextField(blank=True)
    requires_purchase = models.BooleanField(default=False)
    # What the officer has to check before saying yes: their own calendar (a
    # task), a quantity in stock, or the calendar of an item or venue. See
    # ismp/service_kinds.py.
    fulfilment_kind = models.CharField(
        max_length=10,
        choices=[("task", "Do something for me"), ("stock", "Borrow or issue from stock (by quantity)"), ("booking", "Book an item, vehicle or venue (for a time)")],
        default="task",
    )

    # Withdrawn services remain available to historical requests,
    # but cannot be requested as new services.
    is_active = models.BooleanField(default=True)

    # Defines the service-specific form fields shown to the user.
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

class ServiceTitleOption(models.Model):
    service = models.ForeignKey(
        Service,
        on_delete=models.CASCADE,
        related_name="title_options",
    )
    title = models.CharField(max_length=200)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
 
    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["service", "title"],
                name="unique_service_title_option",
            )
        ]
 
    def __str__(self):
        return f"{self.service.name}: {self.title}"
 
class Campus(models.Model):
    name = models.CharField(max_length=100, unique=True)
    location = models.CharField(max_length=150, blank=True)

    class Meta:
        verbose_name = "Campus"
        verbose_name_plural = "Campuses"

    def __str__(self):
        return self.name


class School(models.Model):
    """A school that belongs to one campus."""

    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="schools",
    )
    name = models.CharField(max_length=150)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["campus", "name"], name="unique_school_name_per_campus"
            )
        ]

    def __str__(self):
        return self.name


class Incident(models.Model):
    STATUS_CHOICES = (
        ("OPEN", "Open"),
        ("IN_PROGRESS", "In Progress"),
        ("PENDING", "Pending"),
        ("PENDING_PARTS", "Pending Parts"),
        ("REOPENED", "Reopened"),
        ("RESOLVED", "Resolved"),
        ("CLOSED", "Closed"),
    )

    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="incidents",
        null=True,
        blank=True,
    )
    reporter_name = models.CharField(max_length=150, blank=True)
    reporter_email = models.EmailField(blank=True)
    reporter_phone = models.CharField(max_length=30, blank=True)
    SOURCE_CHOICES = (
        ("public", "Public"),
        ("portal", "Portal"),
    )
    is_anonymous = models.BooleanField(default=False)
    reporter_role = models.CharField(max_length=50, blank=True)
    consent_given = models.BooleanField(default=False)
    consent_at = models.DateTimeField(null=True, blank=True)
    latitude = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True
    )
    longitude = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True
    )
    source = models.CharField(
        max_length=20, choices=SOURCE_CHOICES, default="portal"
    )
    track_failed_attempts = models.PositiveSmallIntegerField(
        default=0, editable=False
    )
    track_locked_until = models.DateTimeField(
        null=True, blank=True, editable=False
    )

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
    school = models.ForeignKey(
        School,
        on_delete=models.PROTECT,
        related_name="incidents",
        null=True,
        blank=True,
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
    sla_due_at = models.DateTimeField(null=True, blank=True)
    sla_escalation_episode = models.PositiveIntegerField(default=1)
    sla_target_minutes = models.PositiveIntegerField(null=True, blank=True)
    sla_clock_started_at = models.DateTimeField(null=True, blank=True)
    sla_paused_at = models.DateTimeField(null=True, blank=True)
    sla_remaining_seconds = models.PositiveIntegerField(null=True, blank=True)
    sla_paused_seconds = models.PositiveIntegerField(default=0)
    sla_breach_at = models.DateTimeField(null=True, blank=True)
    unpicked_since = models.DateTimeField(null=True, blank=True)
    unpicked_episode = models.PositiveIntegerField(default=1)
    ticket_number = models.CharField(max_length=30, unique=True)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="OPEN",
    )

    deleted_at = models.DateTimeField(null=True, blank=True)

    # Set by the ticket status update endpoint (CA-03).
    resolution_summary = models.TextField(blank=True, default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closure_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="assigned_incidents",
        null=True,
        blank=True,
    )
    auto_assigned = models.BooleanField(default=False)
    routing_reason = models.TextField(blank=True, default="")
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Incident"
        verbose_name_plural = "Incidents"

        indexes = [
    models.Index(fields=["campus", "department", "status"], name="inc_scope_status_idx"),
    models.Index(fields=["assigned_to", "status"], name="inc_assignee_status_idx"),
    models.Index(fields=["created_at"], name="inc_created_idx"),
    models.Index(fields=["sla_due_at"], name="inc_sla_due_idx"),
]

    def save(self, *args, **kwargs):
        if (
            self._state.adding
            and self.unpicked_since is None
            and self.status not in {"RESOLVED", "CLOSED"}
            and (self.assigned_to_id is None or self.accepted_at is None)
        ):
            self.unpicked_since = timezone.now()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.ticket_number
class IncidentTitleOption(models.Model):
    subcategory = models.ForeignKey(
        Subcategory,
        on_delete=models.CASCADE,
        related_name="title_options",
    )
    title = models.CharField(max_length=200)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["subcategory", "title"],
                name="unique_title_option_per_subcategory",
            )
        ]

    def __str__(self):
        return f"{self.subcategory.name}: {self.title}"

class IncidentSlaEscalation(models.Model):
    EVENT_AT_RISK = "AT_RISK"
    EVENT_BREACHED = "BREACHED"
    EVENT_TIER2_OVERDUE = "TIER2_OVERDUE"
    EVENT_TIER3_OVERDUE = "TIER3_OVERDUE"
    EVENT_UNPICKED = "UNPICKED"
    EVENT_TIER2_ELAPSED = "TIER2_ELAPSED"
    EVENT_TIER3_ELAPSED = "TIER3_ELAPSED"
    EVENT_MANUAL_TIER2 = "MANUAL_TIER2"
    EVENT_MANUAL_TIER3 = "MANUAL_TIER3"
    EVENT_CHOICES = (
        (EVENT_AT_RISK, "At risk"),
        (EVENT_BREACHED, "Breached"),
        (EVENT_TIER2_OVERDUE, "Tier 2 overdue"),
        (EVENT_TIER3_OVERDUE, "Tier 3 overdue"),
        (EVENT_UNPICKED, "Unpicked assignment"),
        (EVENT_TIER2_ELAPSED, "Tier 2 escalation"),
        (EVENT_TIER3_ELAPSED, "Tier 3 escalation"),
        (EVENT_MANUAL_TIER2, "Escalated to Tier 2 manually"),
        (EVENT_MANUAL_TIER3, "Escalated to Tier 3 manually"),
    )

    incident = models.ForeignKey(
        Incident,
        on_delete=models.PROTECT,
        related_name="sla_escalations",
    )
    episode = models.PositiveIntegerField()
    event_type = models.CharField(max_length=20, choices=EVENT_CHOICES)
    tier = models.PositiveSmallIntegerField(default=1)
    unpicked_episode = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="acknowledged_sla_escalations",
        null=True,
        blank=True,
    )
    notifications_sent_at = models.DateTimeField(null=True, blank=True)
    reason = models.TextField(blank=True)
    escalated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="manual_sla_escalations",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "incident",
                    "episode",
                    "event_type",
                    "tier",
                    "unpicked_episode",
                ],
                name="unique_incident_sla_trigger_per_episode_tier",
            )
        ]

    def save(self, *args, **kwargs):
        self.tier = {
            self.EVENT_AT_RISK: 0,
            self.EVENT_BREACHED: 1,
            self.EVENT_TIER2_OVERDUE: 2,
            self.EVENT_TIER3_OVERDUE: 3,
            self.EVENT_UNPICKED: 2,
            self.EVENT_TIER2_ELAPSED: 2,
            self.EVENT_TIER3_ELAPSED: 3,
            self.EVENT_MANUAL_TIER2: 2,
            self.EVENT_MANUAL_TIER3: 3,
        }[self.event_type]
        super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"{self.incident.ticket_number}: {self.event_type} "
            f"(episode {self.episode})"
        )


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


def generate_request_number():
    """Return the next number in the form REQ-YYYYMMDD-0001."""
    today = date.today().strftime("%Y%m%d")

    existing = ServiceRequest.objects.filter(
        ticketNumber__startswith="REQ-",
    ).values_list("ticketNumber", flat=True)

    # Only count numbers already in the new format, so the old long
    # REQ-<random> numbers are ignored.
    highest_number = 0
    for number in existing:
        match = re.match(r"^REQ-\d{8}-(\d{4,})$", number or "")
        if match:
            highest_number = max(highest_number, int(match.group(1)))

    return f"REQ-{today}-{highest_number + 1:04d}"

class ServiceRequest(models.Model):
    TYPE_CHOICES = (
        ("INCIDENT", "Incident"),
        ("SERVICE", "Service"),
    )

    STATUS_CHOICES = (
        ("SUBMITTED", "Submitted"),
        ("PENDING_APPROVAL", "Pending Approval"),
        ("OPEN", "Open"),
        ("IN_PROGRESS", "In Progress"),
        ("PENDING_PARTS", "Pending Parts"),
        ("REOPENED", "Reopened"),
        ("RESOLVED", "Resolved"),
        ("CLOSED", "Closed"),
    )

    URGENCY_CHOICES = (
        ("LOW", "Low"),
        ("MEDIUM", "Medium"),
        ("HIGH", "High"),
        ("CRITICAL", "Critical"),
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

    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )
    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )
    school = models.ForeignKey(
        School,
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )

    required_by = models.DateTimeField(
        null=True,
        blank=True,
    )

    # Who raised the request. Nullable so anonymous submissions still work.
    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )

    category = models.CharField(max_length=100)
    description = models.TextField()
    reportedBy = models.CharField(max_length=255)

    # Service request form fields. Blank so incident tickets and requests
    # created before this form existed stay valid.
    title = models.CharField(max_length=200, blank=True)
    service_location = models.CharField(max_length=255, blank=True)
    urgency = models.CharField(
        max_length=20,
        choices=URGENCY_CHOICES,
        blank=True,
    )
    business_justification = models.TextField(blank=True)

    # Service-specific answers supplied for this request.
    service_details = models.JSONField(
        default=dict,
        blank=True,
    )
    service_subcategory = models.ForeignKey(
        ServiceSubcategory,
        on_delete=models.PROTECT,
        related_name="tickets",
        null=True,
        blank=True,
    )
    # Typed in when the requester chose "Other" for the service.
    service_other = models.CharField(max_length=200, blank=True)

    # Replay protection for submission retries.
    idempotency_key = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
    )

    # Hash of the submitted payload, used to spot retries without a key.
    request_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        db_index=True,
    )

    # Soft delete.
    deleted_at = models.DateTimeField(null=True, blank=True)

    # Set by the ticket status update endpoint (CA-03).
    resolution_summary = models.TextField(blank=True, default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closure_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    createdAt = models.DateTimeField(auto_now_add=True)
    updatedAt = models.DateTimeField(auto_now=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="assigned_service_requests",
        null=True,
        blank=True,
    )
    auto_assigned = models.BooleanField(default=False)
    routing_reason = models.TextField(blank=True, default="")
    accepted_at = models.DateTimeField(null=True, blank=True)

    # The delivery steps of a request: approved or declined, then provided,
    # then completed (resolved). See ismp/request_lifecycle.py.
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="approved_service_requests",
        null=True,
        blank=True,
    )
    provided_at = models.DateTimeField(null=True, blank=True)
    provided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="provided_service_requests",
        null=True,
        blank=True,
    )
    declined_at = models.DateTimeField(null=True, blank=True)
    declined_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="declined_service_requests",
        null=True,
        blank=True,
    )
    decline_reason = models.TextField(blank=True, default="")

    # What the officer offered when they approved: kept so the requester's
    # email and the ticket page say the same thing. See request_lifecycle.py.
    offer = models.JSONField(default=dict, blank=True)
    # When the officer will do the work, for a task. Goes on their calendar.
    scheduled_start = models.DateTimeField(null=True, blank=True)
    scheduled_end = models.DateTimeField(null=True, blank=True)

    # SLA clock in working time, same meaning as on Incident.
    sla_due_at = models.DateTimeField(null=True, blank=True)
    sla_target_minutes = models.PositiveIntegerField(null=True, blank=True)
    sla_clock_started_at = models.DateTimeField(null=True, blank=True)
    sla_paused_at = models.DateTimeField(null=True, blank=True)
    sla_remaining_seconds = models.PositiveIntegerField(null=True, blank=True)
    sla_paused_seconds = models.PositiveIntegerField(default=0)

    # When the request last became unpicked: no assignee, or not accepted.
    unpicked_since = models.DateTimeField(null=True, blank=True)
    unpicked_episode = models.PositiveIntegerField(default=1)

    class Meta:
        indexes = [
        models.Index(fields=["campus", "department", "status"], name="req_scope_status_idx"),
        models.Index(fields=["assigned_to", "status"], name="req_assignee_status_idx"),
        models.Index(fields=["createdAt"], name="req_created_idx"),
    ]

    
    def save(self, *args, **kwargs):
        if not self.ticketNumber:
            if self.ticket_type == "INCIDENT":
                # Legacy incident tickets keep their old format.
                self.ticketNumber = f"INC-{uuid.uuid4().hex.upper()}"
            else:
                self.ticketNumber = generate_request_number()

        if (
            self._state.adding
            and self.ticket_type == "SERVICE"
            and self.unpicked_since is None
            and self.status not in {"RESOLVED", "CLOSED"}
            and (self.assigned_to_id is None or self.accepted_at is None)
        ):
            self.unpicked_since = timezone.now()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.ticketNumber


class ServiceRequestEscalation(models.Model):
    """A service request nobody picked up in time, raised to the supervisors.

    One row per unpicked spell: if the request is unassigned again later,
    its unpicked_episode goes up and it can escalate once more.
    """

    service_request = models.ForeignKey(
        ServiceRequest,
        on_delete=models.CASCADE,
        related_name="escalations",
    )
    unpicked_episode = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    notifications_sent_at = models.DateTimeField(null=True, blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="acknowledged_service_escalations",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["service_request", "unpicked_episode"],
                name="unique_service_escalation_per_unpicked_episode",
            )
        ]

    def __str__(self):
        return f"{self.service_request} unpicked #{self.unpicked_episode}"


def service_request_attachment_upload_to(instance, filename):
    """Store service-request evidence under a generated filename."""
    extension = filename.rsplit(".", 1)[-1].lower()
    return f"service-request-evidence/{uuid.uuid4().hex}.{extension}"


class ServiceRequestAttachment(models.Model):
    """A supporting document attached to a service-request ticket."""

    ticket = models.ForeignKey(
        ServiceRequest,
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    file = models.FileField(
        upload_to=service_request_attachment_upload_to,
    )
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100)
    size = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Service request attachment"
        verbose_name_plural = "Service request attachments"

    def __str__(self):
        return self.original_name


def certificate_signature_upload_to(instance, filename):
    """Store a signature image privately, under a generated filename.

    Same private storage as the ticket attachments: never a path the public
    can guess or fetch. The extension is normalised, because the file has
    already been re-encoded to PNG by the time it gets here.
    """
    extension = (
        filename.rsplit(".", 1)[-1].lower() if "." in (filename or "") else "png"
    )
    if extension not in {"png", "jpg", "jpeg"}:
        extension = "png"
    return f"certificate-signatures/{uuid.uuid4().hex}.{extension}"


class ServiceCertificate(models.Model):
    """The Service Completion Certificate for one service request (B1).

    Made by the system the moment an officer says the work is done; there is
    only ever one per ticket, so resolving the request twice changes nothing.
    The content is copied from the ticket rather than read live, so an
    approved certificate still reads the same years later. ``content_hash``
    is what proves it has not been altered since it was signed: see
    ismp/certificates.py.
    """

    STATUS_AWAITING_OFFICER = "awaiting_officer"
    STATUS_AWAITING_SUPERVISOR = "awaiting_supervisor"
    STATUS_AWAITING_HEAD = "awaiting_head"
    STATUS_RETURNED_FOR_CHANGES = "returned_for_changes"
    STATUS_APPROVED = "approved"
    STATUS_CHOICES = (
        (STATUS_AWAITING_OFFICER, "Awaiting officer signature"),
        (STATUS_AWAITING_SUPERVISOR, "Awaiting supervisor signature"),
        (STATUS_AWAITING_HEAD, "Awaiting head of department signature"),
        (STATUS_RETURNED_FOR_CHANGES, "Returned for changes"),
        (STATUS_APPROVED, "Issued"),
    )

    REVIEW_SATISFACTORY = "satisfactory"
    REVIEW_NEEDS_FOLLOW_UP = "needs_follow_up"
    REVIEW_CHOICES = (
        (REVIEW_SATISFACTORY, "Work completed satisfactorily"),
        (REVIEW_NEEDS_FOLLOW_UP, "Needs follow-up"),
    )

    service_request = models.OneToOneField(
        ServiceRequest,
        on_delete=models.CASCADE,
        related_name="certificate",
    )
    certificate_no = models.CharField(max_length=20, unique=True)
    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default=STATUS_AWAITING_OFFICER,
    )
    public_token = models.CharField(max_length=64, unique=True)
    public_enabled = models.BooleanField(default=True)

    # The officer who has to review and sign it. Kept here because the ticket
    # loses its assignee when a requester reopens it.
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="service_certificates",
        null=True,
        blank=True,
    )

    # The certificate's content, as it stood when it was signed.
    request_number = models.CharField(max_length=50, blank=True)
    department_name = models.CharField(max_length=150, blank=True)
    campus_name = models.CharField(max_length=150, blank=True)
    location = models.CharField(max_length=255, blank=True)
    nature_of_work = models.CharField(max_length=255, blank=True)
    requested_by = models.CharField(max_length=255, blank=True)
    requested_on = models.DateTimeField(null=True, blank=True)
    work_started_at = models.DateTimeField(null=True, blank=True)
    work_completed_at = models.DateTimeField(null=True, blank=True)
    # [{"description": "...", "quantity": "..."}]. The officer may edit these
    # rows only while the certificate is still with them.
    work_done = models.JSONField(default=list, blank=True)

    review_comment = models.TextField(blank=True, default="")
    review_result = models.CharField(
        max_length=20,
        choices=REVIEW_CHOICES,
        blank=True,
        default="",
    )
    content_hash = models.CharField(max_length=64, blank=True, default="")
    approved_at = models.DateTimeField(null=True, blank=True)
    # The requester reopened the ticket after it was approved. The approved
    # certificate is kept as it is; this is the flag both staff sides see.
    reopened_after_approval = models.BooleanField(default=False)
    reopened_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Service completion certificate"
        verbose_name_plural = "Service completion certificates"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["status", "created_at"],
                name="cert_status_created_idx",
            ),
        ]

    def __str__(self):
        return self.certificate_no

    @property
    def is_approved(self):
        return self.status == self.STATUS_APPROVED


class CertificateSignature(models.Model):
    """One person's signature on a Service Completion Certificate.

    An approved certificate has exactly three: the Action Officer who completed
    the work, the Department Supervisor who checked it, and the Head of
    Department who authorised it. The image is stored in private storage and is
    re-encoded before it is saved.
    """

    ROLE_OFFICER = "officer"
    ROLE_SUPERVISOR = "supervisor"
    ROLE_HEAD = "head"
    ROLE_CHOICES = (
        (ROLE_OFFICER, "Completed by: Action Officer"),
        (ROLE_SUPERVISOR, "Verified by: Department Supervisor"),
        (ROLE_HEAD, "Approved by: Head of Department"),
    )

    METHOD_DRAWN = "drawn"
    METHOD_TYPED = "typed"
    METHOD_UPLOADED = "uploaded"
    METHOD_CHOICES = (
        (METHOD_DRAWN, "Drawn"),
        (METHOD_TYPED, "Typed"),
        (METHOD_UPLOADED, "Uploaded"),
    )

    certificate = models.ForeignKey(
        ServiceCertificate,
        on_delete=models.CASCADE,
        related_name="signatures",
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="certificate_signatures",
        null=True,
        blank=True,
    )
    # Snapshot of who signed, so the certificate stays readable afterwards.
    signed_name = models.CharField(max_length=150, blank=True)
    # The ISMP role the signer actually holds ("Action Officer",
    # "Department Supervisor", "Department Head", "Administrator"). Kept
    # separately from ``role`` so an Administrator who signs in place of the
    # supervisor is still named as an Administrator on the certificate.
    signer_role = models.CharField(max_length=100, blank=True)
    signed_at = models.DateTimeField(default=timezone.now)
    method = models.CharField(max_length=20, choices=METHOD_CHOICES)
    image = models.FileField(
        upload_to=certificate_signature_upload_to,
        blank=True,
    )
    typed_name = models.CharField(max_length=150, blank=True)
    # What the signer said about the work. The officer may leave it blank; the
    # supervisor and the head of department must write one.
    comment = models.TextField(blank=True, default="")
    # Set when this step was signed by a backup, naming the step's owner:
    # "Department Supervisor" or "Head of Department". Blank means the signer
    # filled their own step.
    on_behalf_of = models.CharField(max_length=100, blank=True, default="")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    # The certificate's hash at the moment this person signed it.
    content_hash = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        verbose_name = "Certificate signature"
        verbose_name_plural = "Certificate signatures"
        ordering = ["role", "signed_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["certificate", "role"],
                name="one_signature_per_cert_role",
            )
        ]

    def __str__(self):
        return f"{self.get_role_display()} - {self.signed_name}"


class WorkNote(models.Model):
    """An internal work note on a ticket (CA-04).

    Staff only. Never add this model to a requester-facing serializer or
    view: requesters must not see work notes.
    """

    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="work_notes",
        null=True,
        blank=True,
    )
    service_request = models.ForeignKey(
        ServiceRequest,
        on_delete=models.CASCADE,
        related_name="work_notes",
        null=True,
        blank=True,
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="work_notes",
        null=True,
        blank=True,
    )
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Work note"
        verbose_name_plural = "Work notes"
        ordering = ["created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        incident__isnull=False,
                        service_request__isnull=True,
                    )
                    | models.Q(
                        incident__isnull=True,
                        service_request__isnull=False,
                    )
                ),
                name="work_note_has_exactly_one_ticket",
                
            )
        ]

    def __str__(self):
        return f"Work note #{self.pk}"


class TicketPublicMessage(models.Model):
    """A message explicitly intended to be visible to the ticket requester."""

    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="public_messages",
        null=True,
        blank=True,
    )
    service_request = models.ForeignKey(
        ServiceRequest,
        on_delete=models.CASCADE,
        related_name="public_messages",
        null=True,
        blank=True,
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="ticket_public_messages",
        null=True,
        blank=True,
    )
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Ticket public message"
        verbose_name_plural = "Ticket public messages"
        ordering = ["created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        incident__isnull=False,
                        service_request__isnull=True,
                    )
                    | models.Q(
                        incident__isnull=True,
                        service_request__isnull=False,
                    )
                ),
                name="ticket_public_message_has_exactly_one_ticket",
            )
        ]

    def __str__(self):
        return f"Public message #{self.pk}"


class PurchaseRequisition(models.Model):
    """A request to buy parts or supplies for a ticket (CA-05).

    Created by an Action Officer. It is routed to the Department
    Supervisor of the ticket's campus and department.
    """

    STATUS_PENDING = "PENDING_APPROVAL"
    STATUS_APPROVED = "APPROVED"
    STATUS_REJECTED = "REJECTED"
    STATUS_PENDING_EXECUTIVE = "PENDING_EXECUTIVE"
    STATUS_CHOICES = (
        (STATUS_PENDING, "Pending Approval"),
        (STATUS_PENDING_EXECUTIVE, "Awaiting Executive Approval"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
    )

    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="requisitions",
        null=True,
        blank=True,
    )
    service_request = models.ForeignKey(
        ServiceRequest,
        on_delete=models.CASCADE,
        related_name="requisitions",
        null=True,
        blank=True,
    )
    # Copied from the ticket when the requisition is created, so the
    # Campus Lead's approval queue can be filtered by scope.
    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="requisitions",
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="requisitions",
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="requisitions",
        null=True,
        blank=True,
    )
    item = models.CharField(max_length=200)
    quantity = models.PositiveIntegerField(
        validators=[MinValueValidator(1)]
    )
    estimated_cost = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    justification = models.TextField()
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    # DH-04: capital (high-value) requisitions need Level 4 sign-off.
    is_capital = models.BooleanField(default=False)
    executive_decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="requisitions_decided",
        null=True,
        blank=True,
    )
    executive_decided_at = models.DateTimeField(null=True, blank=True)
    executive_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Purchase requisition"
        verbose_name_plural = "Purchase requisitions"
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        incident__isnull=False,
                        service_request__isnull=True,
                    )
                    | models.Q(
                        incident__isnull=True,
                        service_request__isnull=False,
                    )
                ),
                name="requisition_has_exactly_one_ticket",
            ),
            models.UniqueConstraint(
                fields=["incident"],
                condition=models.Q(status="PENDING_APPROVAL"),
                name="one_pending_requisition_per_incident",
            ),
            models.UniqueConstraint(
                fields=["service_request"],
                condition=models.Q(status="PENDING_APPROVAL"),
                name="one_pending_requisition_per_service_request",
            ),
        ]

    def __str__(self):
        return f"Requisition #{self.pk}: {self.item}"


class PurchaseRequisitionAuditEntry(models.Model):
    """Append-only decision history for one purchase requisition."""

    ACTION_APPROVED = "APPROVED"
    ACTION_REJECTED = "REJECTED"
    ACTION_CHOICES = (
        (ACTION_APPROVED, "Approved"),
        (ACTION_REJECTED, "Rejected"),
    )

    requisition = models.ForeignKey(
        PurchaseRequisition,
        on_delete=models.PROTECT,
        related_name="audit_entries",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="requisition_audit_entries",
        null=True,
        blank=True,
    )
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Purchase requisition audit entry"
        verbose_name_plural = "Purchase requisition audit entries"
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["requisition"],
                condition=models.Q(
                    action__in=["APPROVED", "REJECTED"]
                ),
                name="one_requisition_decision",
            )
        ]

    def __str__(self):
        return f"Requisition audit #{self.pk}: {self.action}"

class ImmutableAuditEntryError(RuntimeError):
    """Raised when code tries to change or delete a ticket audit entry."""


class AuditEntryQuerySet(models.QuerySet):
    """Blocks bulk edits and deletes. Creating entries is still allowed."""

    def update(self, **kwargs):
        raise ImmutableAuditEntryError(
            "Audit entries cannot be updated."
        )

    def delete(self):
        raise ImmutableAuditEntryError(
            "Audit entries cannot be deleted."
        )

    def bulk_update(self, objs, fields, batch_size=None):
        raise ImmutableAuditEntryError(
            "Audit entries cannot be updated."
        )
    

class TicketAuditEntry(models.Model):
    """One recorded change to a ticket (CA-02 onwards).

    Append-only: entries are never edited or deleted by application code.
    ``action`` is plain text with no fixed choices, so other stories add
    their own actions (reassigned, priority changed, ...) without a
    migration. A change to a field is recorded as one entry with its
    before and after values.
    """

    ACTION_SELF_ASSIGNED = "SELF_ASSIGNED"
    ACTION_ACCEPTED = "ACCEPTED"
    ACTION_REASSIGNED = "REASSIGNED"
    ACTION_PRIORITY_CHANGED = "PRIORITY_CHANGED"
    ACTION_STATUS_CHANGED = "STATUS_CHANGED"
    ACTION_STATUS_HISTORY_STARTED = "STATUS_HISTORY_STARTED"
    ACTION_PUBLIC_MESSAGE_SENT = "PUBLIC_MESSAGE_SENT"
    ACTION_SLA_ESCALATION_ACKNOWLEDGED = "SLA_ESCALATION_ACKNOWLEDGED"
    ACTION_AUTO_ASSIGNED = "AUTO_ASSIGNED"
    ACTION_AUTO_CLOSED = "AUTO_CLOSED"
    # A borrowed item came back and the officer closed the request with it.
    ACTION_CLOSED_AT_RETURN = "CLOSED_AT_RETURN"
    # The officer sent the request to the procurement system and closed it.
    ACTION_FORWARDED_TO_PROCUREMENT = "FORWARDED_TO_PROCUREMENT"
    ACTION_RETURNED_TO_QUEUE = "RETURNED_TO_QUEUE"
    ACTION_TRANSFERRED = "TRANSFERRED"
    ACTION_TICKET_CREATED = "TICKET_CREATED"
    ACTION_FIELD_EDITED = "FIELD_EDITED"
    ACTION_REQUISITION_RAISED = "REQUISITION_RAISED"
    ACTION_REQUISITION_APPROVED = "REQUISITION_APPROVED"
    ACTION_REQUISITION_REJECTED = "REQUISITION_REJECTED"
    ACTION_SLA_ESCALATED = "SLA_ESCALATED"
    ACTION_TICKET_DELETED = "TICKET_DELETED"
    ACTION_REQUEST_APPROVED = "REQUEST_APPROVED"
    ACTION_REQUEST_DECLINED = "REQUEST_DECLINED"
    ACTION_REQUEST_PROVIDED = "REQUEST_PROVIDED"
    ACTION_TICKET_RESTORED = "TICKET_RESTORED"
    # Service completion certificate (B1).
    ACTION_CERTIFICATE_CREATED = "CERTIFICATE_CREATED"
    ACTION_CERTIFICATE_SIGNED = "CERTIFICATE_SIGNED"
    ACTION_CERTIFICATE_APPROVED = "CERTIFICATE_APPROVED"
    ACTION_CERTIFICATE_RETURNED = "CERTIFICATE_RETURNED"
    ACTION_CERTIFICATE_REOPENED = "CERTIFICATE_REOPENED"
    ACTION_CERTIFICATE_ALTERED = "CERTIFICATE_ALTERED"
    ACTION_CERTIFICATE_PUBLICITY = "CERTIFICATE_PUBLICITY_CHANGED"

    incident = models.ForeignKey(
        Incident,
        on_delete=models.PROTECT,
        related_name="audit_entries",
        null=True,
        blank=True,
    )
    service_request = models.ForeignKey(
        ServiceRequest,
        on_delete=models.PROTECT,
        related_name="audit_entries",
        null=True,
        blank=True,
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="audit_entries",
        null=True,
        blank=True,
    )
    # Snapshots, so the record still says who acted and on which ticket
    # even if the profile or ticket later changes.
    actor_name = models.CharField(max_length=150, blank=True)
    actor_role = models.CharField(max_length=30, blank=True)
    # The authorization facts at the moment of the action. ``actor_role`` alone
    # stopped meaning one thing once a person could hold several roles: it says
    # "Department Head" without saying which department. These snapshots are
    # written from the active context, and an Administrator acting with
    # Department Head-equivalent capability is recorded as an Administrator.
    actor_role_code = models.CharField(max_length=40, blank=True)
    actor_scope = models.CharField(max_length=12, blank=True)
    actor_campus = models.CharField(max_length=150, blank=True)
    actor_school = models.CharField(max_length=150, blank=True)
    actor_department = models.CharField(max_length=150, blank=True)
    actor_source = models.CharField(max_length=16, blank=True)
    ticket_number = models.CharField(max_length=50, blank=True)
    action = models.CharField(max_length=40)
    field = models.CharField(max_length=60, blank=True)
    old_value = models.TextField(blank=True)
    new_value = models.TextField(blank=True)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False) 
    
      
    objects = AuditEntryQuerySet.as_manager()

    class Meta:
        verbose_name = "Ticket audit entry"
        verbose_name_plural = "Ticket audit entries"
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["ticket_number", "created_at"], name="aud_ticket_created_idx"),
            models.Index(fields=["action", "created_at"], name="aud_action_created_idx"),
            models.Index(fields=["actor", "created_at"], name="aud_actor_created_idx"),
            models.Index(fields=["created_at"], name="aud_created_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        incident__isnull=False,
                        service_request__isnull=True,
                    )
                    | models.Q(
                        incident__isnull=True,
                        service_request__isnull=False,
                    )
                ),
                name="audit_entry_has_exactly_one_ticket",
            )
        ]

    def save(self, *args, **kwargs):
        # Only the first save (the insert) is allowed.
        if not self._state.adding:
            raise ImmutableAuditEntryError(
                "Audit entries cannot be modified."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableAuditEntryError("Audit entries cannot be deleted.")

    def __str__(self):
        return f"Audit #{self.pk}: {self.action}"

class UserProfile(models.Model):
    """The signed-in user's profile and account details."""

    ROLE_CHOICES = (
        ("Staff", "Staff"),
        ("Teacher", "Teacher"),
        ("Public Reporter", "Public Reporter"),
        ("Administrator", "Administrator"),
        ("Action Officer", "Action Officer"),
        ("Department Supervisor", "Department Supervisor"),
        ("Department Head", "Department Head"),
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
    auth_subject = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True,
    )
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

    avatar = models.TextField(blank=True)
    two_factor = models.BooleanField(default=False)
    login_alerts = models.BooleanField(default=True)
    last_login_at = models.DateTimeField(null=True, blank=True)
    password_changed_at = models.DateTimeField(null=True, blank=True)

    notify_ticket_updates = models.BooleanField(default=True)
    notify_reminders = models.BooleanField(default=True)
    notify_announcements = models.BooleanField(default=True)
    notify_email_digest = models.BooleanField(default=False)

    theme = models.CharField(
        max_length=10,
        choices=THEME_CHOICES,
        default="light",
    )
    reduce_motion = models.BooleanField(default=False)

    # Set while the person is away (leave, illness). A certificate step that
    # belongs to an absent supervisor or head is signed by an Administrator
    # instead; the certificate says so. ``away_until`` is optional: only the
    # person sees it, nothing expires automatically.
    is_away = models.BooleanField(default=False)
    away_until = models.DateField(null=True, blank=True)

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


class ResolverAvailability(models.Model):
    """Whether a resolver can be given new tickets automatically.

    One row per officer, created the first time it is needed. An officer
    with no row counts as available with no cap. The cap is the most active
    tickets automatic assignment will give them; it never blocks a manual
    pick. The officer changes ``is_available``; an administrator sets the
    cap in the Django admin.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="availability",
    )
    is_available = models.BooleanField(default=True)
    ticket_cap = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text=(
            "Most active tickets automatic assignment will give this "
            "officer. Leave empty for no limit."
        ),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Resolver availability"
        verbose_name_plural = "Resolver availability"

    def __str__(self):
        state = "available" if self.is_available else "unavailable"
        return f"{self.user.get_username()} ({state})"


class DepartmentAssignmentRotation(models.Model):
    """Last resolver selected for a department and campus round-robin."""

    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        related_name="assignment_rotations",
    )
    campus = models.ForeignKey(
        Campus,
        on_delete=models.CASCADE,
        related_name="department_assignment_rotations",
    )
    last_resolver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="+",
        null=True,
        blank=True,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["department", "campus"],
                name="unique_department_campus_assignment_rotation",
            )
        ]


class SuggestedResolver(models.Model):
    """An officer a ticket is suggested for while it waits unassigned.

    Created when no officer can take a ticket automatically. Cleared when
    the ticket is picked or reassigned. Exactly one of ``incident`` and
    ``service_request`` is set.
    """

    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="suggested_resolvers",
        null=True,
        blank=True,
    )
    service_request = models.ForeignKey(
        ServiceRequest,
        on_delete=models.CASCADE,
        related_name="suggested_resolvers",
        null=True,
        blank=True,
    )
    resolver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="suggested_tickets",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Suggested resolver"
        verbose_name_plural = "Suggested resolvers"
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        incident__isnull=False,
                        service_request__isnull=True,
                    )
                    | models.Q(
                        incident__isnull=True,
                        service_request__isnull=False,
                    )
                ),
                name="suggested_resolver_has_exactly_one_ticket",
            ),
            models.UniqueConstraint(
                fields=["incident", "resolver"],
                condition=models.Q(incident__isnull=False),
                name="unique_suggested_resolver_per_incident",
            ),
            models.UniqueConstraint(
                fields=["service_request", "resolver"],
                condition=models.Q(service_request__isnull=False),
                name="unique_suggested_resolver_per_service_request",
            ),
        ]

    def __str__(self):
        return f"Suggested #{self.pk}: {self.resolver_id}"
    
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


class SsoSession(models.Model):
    """A signed-in browser, held by ISMP instead of by the browser.

    The Auth access, refresh and ID tokens live in this row (encrypted with
    TOKEN_ENCRYPTION_KEY) so no token is ever reachable from JavaScript. The
    browser only carries an opaque random id, and only its hash is stored here
    so a database dump cannot be replayed as a session.
    """

    session_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sso_sessions",
    )
    access_token = models.TextField(blank=True)
    refresh_token = models.TextField(blank=True)
    id_token = models.TextField(blank=True)
    access_expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=64, blank=True)
    # The ``authorized_systems`` claim Auth sent at sign-in, recorded with the
    # session so the app switcher never has to ask twice. ``None`` means an
    # older session kept none and has not been asked yet; ``[]`` means Auth
    # reported no systems, which is an answer and is not asked again.
    authorized_systems = models.JSONField(null=True, blank=True, default=None)
    # When the copied name and photo were last taken from Auth (see
    # bff.sync_identity). ``None`` means never, which is the case for a session
    # that started before this column existed.
    profile_synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "SSO session"
        verbose_name_plural = "SSO sessions"
        ordering = ["-created_at"]

    def __str__(self):
        return f"SSO session #{self.pk} ({self.user.get_username()})"


class Notification(models.Model):
    """A notification shown on the Notifications page."""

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
    sla_escalation = models.ForeignKey(
        IncidentSlaEscalation,
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
    )
    service_escalation = models.ForeignKey(
        "ServiceRequestEscalation",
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
    ticket_number = models.CharField(max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Notification"
        verbose_name_plural = "Notifications"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["sla_escalation", "user"],
                condition=models.Q(sla_escalation__isnull=False),
                name="unique_sla_notification_per_user",
            ),
            models.UniqueConstraint(
                fields=["service_escalation", "user"],
                condition=models.Q(service_escalation__isnull=False),
                name="unique_service_escalation_notification_per_user",
            ),
        ]

    def __str__(self):
        return self.title


class AppInfo(models.Model):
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
    """The general FAQs not tied to one department."""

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

class DepartmentFaq(models.Model):
    """A FAQ shown for one department. Admins manage these through the API."""

    department = models.ForeignKey(
        "Department",
        on_delete=models.CASCADE,
        related_name="department_faqs",
    )
    question = models.CharField(max_length=300)
    answer = models.TextField()
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Department FAQ"
        verbose_name_plural = "Department FAQs"
        ordering = ["department_id", "position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["department", "question"],
                name="uniq_department_faq_question",
            )
        ]

    def __str__(self):
        return f"{self.department}: {self.question}"

class PopularDepartment(models.Model):
    """Departments highlighted in the Popular Category row."""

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

class RoutingRule(models.Model):
    """Routes new tickets to a campus queue within their department."""

    TICKET_TYPE_CHOICES = (
        ("INCIDENT", "Incident"),
        ("SERVICE", "Service Request"),
    )

    ticket_type = models.CharField(
        max_length=10,
        choices=TICKET_TYPE_CHOICES,
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.CASCADE,
        related_name="routing_rules",
        null=True,
        blank=True,
    )
    campus = models.ForeignKey(
        "Campus",
        on_delete=models.CASCADE,
        related_name="routing_rules",
        null=True,
        blank=True,
    )
    destination_campus = models.ForeignKey(
        "Campus",
        on_delete=models.PROTECT,
        related_name="destination_routing_rules",
        null=True,
        blank=True,
    )
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["ticket_type", "category_id", "campus_id", "id"]

    def __str__(self):
        return f"{self.ticket_type} routing rule #{self.pk}"


class SLATarget(models.Model):
    """Stores incident SLA targets by category and priority."""

    PRIORITY_CHOICES = Subcategory.PRIORITY_CHOICES

    category = models.ForeignKey(
        Category,
        on_delete=models.CASCADE,
        related_name="sla_targets",
    )
    priority = models.CharField(
        max_length=2,
        choices=PRIORITY_CHOICES,
    )
    target_minutes = models.PositiveIntegerField()
    # Warning window before the deadline. Null means "use the platform
    # default", so existing rows keep the historical 60-minute behaviour.
    at_risk_minutes = models.PositiveIntegerField(null=True, blank=True)
    tier2_wait_minutes = models.PositiveIntegerField(null=True, blank=True)
    tier3_wait_minutes = models.PositiveIntegerField(null=True, blank=True)
        # Client escalation matrix: minutes since the ticket was raised (not
    # since the breach). Null means the older after-breach tiers apply.
    tier2_elapsed_minutes = models.PositiveIntegerField(null=True, blank=True)
    tier3_elapsed_minutes = models.PositiveIntegerField(null=True, blank=True)
    unpicked_wait_minutes = models.PositiveIntegerField(
        null=True, blank=True
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["category", "priority"],
                name="unique_sla_target_per_category_priority",
            )
        ]
        ordering = ["category__name", "priority"]

    def __str__(self):
        return (
            f"{self.category.name} - {self.priority}: "
            f"{self.target_minutes} minutes"
        )

def validate_time_zone(value):
    from django.core.exceptions import ValidationError

    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValidationError(
            "Enter a valid time zone name, for example Africa/Kampala."
        ) from None


class SlaConfiguration(models.Model):
    """School-wide SLA settings. There is only ever one row."""

    time_zone = models.CharField(
        max_length=64,
        default="Africa/Kampala",
        validators=[validate_time_zone],
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "SLA configuration"
        verbose_name_plural = "SLA configuration"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return f"SLA configuration ({self.time_zone})"


class SlaDefaultTarget(models.Model):
    """The default SLA target for a priority, in working minutes.

    Used when a category has no target of its own.
    """

    priority = models.CharField(
        max_length=2,
        choices=Subcategory.PRIORITY_CHOICES,
        unique=True,
    )
    target_minutes = models.PositiveIntegerField(
        validators=[MinValueValidator(1)]
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["priority"]
        verbose_name = "SLA default target"
        verbose_name_plural = "SLA default targets"

    def __str__(self):
        return f"{self.priority}: {self.target_minutes} working minutes"


class SlaWorkingDay(models.Model):
    """One weekday of the school week (Monday is 0)."""

    WEEKDAY_CHOICES = (
        (0, "Monday"),
        (1, "Tuesday"),
        (2, "Wednesday"),
        (3, "Thursday"),
        (4, "Friday"),
        (5, "Saturday"),
        (6, "Sunday"),
    )

    weekday = models.PositiveSmallIntegerField(
        choices=WEEKDAY_CHOICES, unique=True
    )
    is_working_day = models.BooleanField(default=False)
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)

    class Meta:
        ordering = ["weekday"]
        verbose_name = "SLA working day"
        verbose_name_plural = "SLA working days"

    def clean(self):
        from django.core.exceptions import ValidationError

        if not self.is_working_day:
            return
        if self.start_time is None or self.end_time is None:
            raise ValidationError(
                "A working day needs a start time and an end time."
            )
        if self.start_time >= self.end_time:
            raise ValidationError(
                {"end_time": "The end time must be after the start time."}
            )

    def __str__(self):
        return self.get_weekday_display()


class SlaBreak(models.Model):
    """A break inside a working day, such as lunch. It does not count."""

    working_day = models.ForeignKey(
        SlaWorkingDay,
        on_delete=models.CASCADE,
        related_name="breaks",
    )
    label = models.CharField(max_length=60, blank=True)
    start_time = models.TimeField()
    end_time = models.TimeField()

    class Meta:
        ordering = ["working_day_id", "start_time"]
        verbose_name = "SLA break"
        verbose_name_plural = "SLA breaks"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.start_time is None or self.end_time is None:
            return
        if self.start_time >= self.end_time:
            raise ValidationError(
                {"end_time": "The break must end after it starts."}
            )
        if not self.working_day_id:
            return
        day = self.working_day
        if (
            day.start_time
            and day.end_time
            and (
                self.start_time < day.start_time
                or self.end_time > day.end_time
            )
        ):
            raise ValidationError(
                "A break must be inside the day's working hours."
            )
        clash = SlaBreak.objects.filter(
            working_day=day,
            start_time__lt=self.end_time,
            end_time__gt=self.start_time,
        ).exclude(pk=self.pk)
        if clash.exists():
            raise ValidationError("Breaks on the same day cannot overlap.")

    def __str__(self):
        return f"{self.label or 'Break'} {self.start_time}-{self.end_time}"


class SlaHoliday(models.Model):
    """A school holiday: the clock does not run on this date."""

    date = models.DateField(unique=True)
    name = models.CharField(max_length=120)

    class Meta:
        ordering = ["date"]
        verbose_name = "SLA holiday"
        verbose_name_plural = "SLA holidays"

    def __str__(self):
        return f"{self.date}: {self.name}"
        



class RootCauseAnalysis(models.Model):
    """Root cause analysis (RCA) for a major incident (DH-03).

    One RCA per incident. It starts as a DRAFT and is SUBMITTED for review.
    An Administrator then either signs it off (SIGNED_OFF, which locks it)
    or returns it for revision (RETURNED, which makes it editable again).
    """

    STATUS_DRAFT = "DRAFT"
    STATUS_SUBMITTED = "SUBMITTED"
    STATUS_RETURNED = "RETURNED"
    STATUS_SIGNED_OFF = "SIGNED_OFF"

    STATUS_CHOICES = (
        (STATUS_DRAFT, "Draft"),
        (STATUS_SUBMITTED, "Submitted for review"),
        (STATUS_RETURNED, "Returned for revision"),
        (STATUS_SIGNED_OFF, "Signed off"),
    )

    incident = models.OneToOneField(
        Incident,
        on_delete=models.PROTECT,
        related_name="rca",
    )
    root_cause = models.TextField(blank=True)
    impact = models.TextField(blank=True)
    corrective_actions = models.TextField(blank=True)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="rcas_created",
        null=True,
        blank=True,
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    # Set when an Administrator signs off or returns the RCA.
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="rcas_reviewed",
        null=True,
        blank=True,
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_comment = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Root cause analysis"
        verbose_name_plural = "Root cause analyses"

    def __str__(self):
        return f"RCA for {self.incident.ticket_number}"

    @property
    def is_locked(self):
        """A signed-off RCA can no longer be changed."""
        return self.status == self.STATUS_SIGNED_OFF


class StatusEmailLog(models.Model):
    """One row per status change we have already handled for email.

    The audit entry is unique here, so the same change can never be emailed
    twice, even if it is saved or retried twice. ``sent`` says whether the
    mail server accepted the message.
    """

    audit_entry = models.OneToOneField(
        TicketAuditEntry,
        on_delete=models.CASCADE,
        related_name="status_email",
    )
    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="status_emails",
    )
    status = models.CharField(max_length=30)
    sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    
@receiver(post_save, sender=IncidentSlaEscalation)
def audit_sla_escalation(sender, instance, created, raw=False, **kwargs):
    """Write a ticket audit entry whenever a new SLA escalation is recorded."""
    if not created or raw:
        return
    # Imported here because ismp.audit imports this module.
    from ismp.audit import record_audit

    manual = instance.escalated_by_id is not None
    record_audit(
        "incident",
        instance.incident,
        instance.escalated_by if manual else None,
        TicketAuditEntry.ACTION_SLA_ESCALATED,
        field="sla_escalation",
        new_value=instance.get_event_type_display(),
        reason=(
            instance.reason
            if manual
            else (
                f"{instance.event_type} escalation #{instance.pk}, "
                f"episode {instance.episode}, tier {instance.tier}"
            )
        ),
    )
class RequesterEmailLog(models.Model):
    """One row per email to a signed-in requester that we already handled.

    Confirmation emails are unique per ticket number. Status emails are
    unique per audit entry, so the same change is never emailed twice.
    ``sent`` says whether the mail server accepted the message.
    """

    KIND_CONFIRMATION = "confirmation"
    KIND_STATUS = "status"
    KIND_CHOICES = (
        (KIND_CONFIRMATION, "Confirmation"),
        (KIND_STATUS, "Status update"),
    )

    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    ticket_number = models.CharField(max_length=50, db_index=True)
    audit_entry = models.OneToOneField(
        TicketAuditEntry,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="requester_email",
    )
    status = models.CharField(max_length=30, blank=True)
    sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["ticket_number"],
                condition=models.Q(kind="confirmation"),
                name="unique_requester_confirmation_per_ticket",
            )
        ]
class OutbreakAlert(models.Model):
    """One automatic gastroenteritis alert for a campus."""

    campus = models.ForeignKey(
        Campus, on_delete=models.PROTECT, related_name="outbreak_alerts"
    )
    case_count = models.PositiveSmallIntegerField()
    sickbay_incidents = models.ManyToManyField(
        Incident, related_name="outbreak_alerts", blank=True
    )
    kitchen_incident = models.ForeignKey(
        Incident, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+",
    )
    facilities_incident = models.ForeignKey(
        Incident, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

class EscalationEmailLog(models.Model):
    """One row per escalation and recipient, so nobody is emailed twice.

    ``sent`` says whether the mail server accepted the message. A row with
    ``sent=False`` is retried while the escalation is still pending.
    """

    escalation = models.ForeignKey(
        IncidentSlaEscalation,
        on_delete=models.CASCADE,
        related_name="emails",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="escalation_emails",
    )
    sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["escalation", "user"],
                name="unique_escalation_email_per_user",
            )
        ]



class TicketFeedback(models.Model):
    """A requester's rating of how their ticket was resolved.

    One per ticket. It is given in the app (``CHANNEL_APP``) or through the
    link in the resolved email (``CHANNEL_EMAIL``). The resolver and
    department are copied from the ticket at the time, so later reassignment
    does not change who the rating belongs to.
    """

    CHANNEL_APP = "app"
    CHANNEL_EMAIL = "email"
    CHANNEL_CHOICES = (
        (CHANNEL_APP, "App"),
        (CHANNEL_EMAIL, "Email link"),
    )

    ticket_number = models.CharField(max_length=50, unique=True)
    kind = models.CharField(max_length=20)
    rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    comment = models.TextField(blank=True, default="")
    channel = models.CharField(
        max_length=10, choices=CHANNEL_CHOICES, default=CHANNEL_APP
    )
    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ticket_feedback",
    )
    resolver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="feedback_received",
    )
    department = models.ForeignKey(
        "Department",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ticket_feedback",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.ticket_number}: {self.rating}/5"


class Resource(models.Model):
    """Something a department keeps for the school to use: stock, a venue, a team.

    One row is one kind of thing at one campus ("Classroom chairs, Kibuli"), so
    the same kind of thing at two campuses is two resources. The units are
    counted: ``total_quantity`` is what the department owns and
    ``under_repair_quantity`` is the part of it out of use. What is out on loan
    is worked out from the allocations, not stored here.
    """

    TYPE_FURNITURE = "FURNITURE"
    TYPE_AV = "AV_EQUIPMENT"
    TYPE_TEACHING = "TEACHING_AIDS"
    TYPE_IT = "IT_EQUIPMENT"
    TYPE_KITCHEN = "KITCHEN_EQUIPMENT"
    TYPE_VEHICLE = "VEHICLE"
    TYPE_VENUE = "VENUE"
    TYPE_SERVICE = "SHARED_SERVICE"
    TYPE_OTHER = "OTHER"
    TYPE_CHOICES = (
        (TYPE_FURNITURE, "Furniture"),
        (TYPE_AV, "AV equipment"),
        (TYPE_TEACHING, "Teaching aids"),
        (TYPE_IT, "IT equipment"),
        (TYPE_KITCHEN, "Kitchen equipment"),
        (TYPE_VEHICLE, "Vehicle"),
        (TYPE_VENUE, "Venue"),
        (TYPE_SERVICE, "Shared service"),
        (TYPE_OTHER, "Other"),
    )

    # What identifies the item, by type. A vehicle is told apart by its number
    # plate, equipment and furniture by a serial number, a venue by how many it
    # seats. Stock counted by the piece (teaching aids, kitchen supplies) and
    # shared services have nothing of the kind.
    FIELD_NUMBER_PLATE = "number_plate"
    FIELD_SERIAL_NUMBER = "serial_number"
    FIELD_SEATING_CAPACITY = "seating_capacity"
    # "Other" has no fixed kind of detail: the person describes what it is, and
    # may say what identifies it (a serial number, an asset tag...) and its value.
    FIELD_ITEM_DESCRIPTION = "item_description"
    FIELD_IDENTIFIER_LABEL = "identifier_label"
    FIELD_IDENTIFIER_VALUE = "identifier_value"
    IDENTIFIER_FIELDS = {
        TYPE_FURNITURE: (FIELD_SERIAL_NUMBER,),
        TYPE_AV: (FIELD_SERIAL_NUMBER,),
        TYPE_IT: (FIELD_SERIAL_NUMBER,),
        TYPE_KITCHEN: (FIELD_SERIAL_NUMBER,),
        TYPE_VEHICLE: (FIELD_NUMBER_PLATE,),
        TYPE_VENUE: (FIELD_SEATING_CAPACITY,),
        TYPE_OTHER: (FIELD_ITEM_DESCRIPTION, FIELD_IDENTIFIER_LABEL, FIELD_IDENTIFIER_VALUE),
    }

    name = models.CharField(max_length=150)
    resource_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="resources"
    )
    campus = models.ForeignKey(
        Campus, on_delete=models.PROTECT, related_name="resources"
    )
    # A venue or a team is booked for a time, not borrowed by the piece.
    is_bookable = models.BooleanField(default=False)
    total_quantity = models.PositiveIntegerField(default=0)
    under_repair_quantity = models.PositiveIntegerField(default=0)
    custodian = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="custodian_of_resources",
        null=True,
        blank=True,
    )
    storage_location = models.CharField(max_length=150, blank=True)
    number_plate = models.CharField(max_length=30, blank=True)
    serial_number = models.CharField(max_length=100, blank=True)
    seating_capacity = models.PositiveIntegerField(null=True, blank=True)
    item_description = models.CharField(max_length=150, blank=True)
    identifier_label = models.CharField(max_length=40, blank=True)
    identifier_value = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    # Setup time kept clear before and after a booking of a venue. Empty means
    # "use the department's rule".
    buffer_before_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    buffer_after_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    retired_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="resources_created",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["department__name", "campus__name", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["department", "campus", "name"],
                name="unique_resource_per_department_and_campus",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    under_repair_quantity__lte=models.F("total_quantity")
                ),
                name="resource_repair_within_total",
            ),
        ]

    @property
    def code(self):
        return f"AST-{self.pk:03d}" if self.pk else ""

    def __str__(self):
        return f"{self.name} ({self.campus})"


class ResourceAdjustment(models.Model):
    """One entry in a resource's history: what changed, by whom, and why."""

    KIND_REGISTERED = "REGISTERED"
    KIND_ADDED = "ADDED"
    KIND_REMOVED = "REMOVED"
    KIND_REPAIR_STARTED = "REPAIR_STARTED"
    KIND_REPAIR_DONE = "REPAIR_DONE"
    KIND_LOST = "LOST"
    KIND_DISPOSED = "DISPOSED"
    KIND_CORRECTED = "CORRECTED"
    KIND_EDITED = "EDITED"
    KIND_RETIRED = "RETIRED"
    KIND_RESTORED = "RESTORED"
    KIND_CHOICES = (
        (KIND_REGISTERED, "Registered"),
        (KIND_ADDED, "Stock added"),
        (KIND_REMOVED, "Stock removed"),
        (KIND_REPAIR_STARTED, "Sent for repair"),
        (KIND_REPAIR_DONE, "Back from repair"),
        (KIND_LOST, "Lost"),
        (KIND_DISPOSED, "Written off"),
        (KIND_CORRECTED, "Count corrected"),
        (KIND_EDITED, "Details edited"),
        (KIND_RETIRED, "Retired"),
        (KIND_RESTORED, "Restored"),
    )

    resource = models.ForeignKey(
        Resource, on_delete=models.CASCADE, related_name="adjustments"
    )
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    # The units this entry is about (0 for a detail edit, a retirement, ...).
    quantity = models.PositiveIntegerField(default=0)
    total_after = models.PositiveIntegerField(default=0)
    under_repair_after = models.PositiveIntegerField(default=0)
    reason = models.TextField(blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="resource_adjustments",
        null=True,
        blank=True,
    )
    # Who acted, kept as text so the entry stays readable if the account changes.
    actor_name = models.CharField(max_length=150, blank=True)
    actor_role = models.CharField(max_length=30, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.resource_id}: {self.kind}"


class ResourceAllocation(models.Model):
    """Units of a resource set aside for, or out on loan to, a service request.

    It starts Reserved when the request is approved, becomes Issued when the
    item is handed over, and ends Returned (with the condition it came back
    in) or Released (the request was declined before anything left). Reserved
    and Issued allocations hold units, so the same units cannot be promised to
    two requests for overlapping times.
    """

    STATUS_RESERVED = "RESERVED"
    STATUS_ISSUED = "ISSUED"
    STATUS_RETURNED = "RETURNED"
    STATUS_RELEASED = "RELEASED"
    STATUS_CHOICES = (
        (STATUS_RESERVED, "Reserved"),
        (STATUS_ISSUED, "Issued"),
        (STATUS_RETURNED, "Returned"),
        (STATUS_RELEASED, "Released"),
    )
    # The statuses that hold units.
    HOLDING = (STATUS_RESERVED, STATUS_ISSUED)

    CONDITION_GOOD = "GOOD"
    CONDITION_DAMAGED = "DAMAGED"
    CONDITION_LOST = "LOST"
    CONDITION_CHOICES = (
        (CONDITION_GOOD, "Good"),
        (CONDITION_DAMAGED, "Damaged, needs repair"),
        (CONDITION_LOST, "Lost"),
    )

    resource = models.ForeignKey(
        Resource, on_delete=models.PROTECT, related_name="allocations"
    )
    service_request = models.ForeignKey(
        ServiceRequest,
        on_delete=models.SET_NULL,
        related_name="allocations",
        null=True,
        blank=True,
    )
    # Kept as text so the loan stays readable if the request is ever removed.
    ticket_number = models.CharField(max_length=50, blank=True)
    quantity = models.PositiveIntegerField()
    starts_at = models.DateTimeField()
    # Open-ended when the request gave no return time.
    ends_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=STATUS_RESERVED
    )
    reserved_at = models.DateTimeField(default=timezone.now)
    reserved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="allocations_reserved",
        null=True,
        blank=True,
    )
    issued_at = models.DateTimeField(null=True, blank=True)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="allocations_issued",
        null=True,
        blank=True,
    )
    returned_at = models.DateTimeField(null=True, blank=True)
    returned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="allocations_returned",
        null=True,
        blank=True,
    )
    condition = models.CharField(
        max_length=10, choices=CONDITION_CHOICES, blank=True
    )
    return_note = models.TextField(blank=True)
    # What a booking of a venue is for, and who it is for. A booking made
    # straight on the calendar has no request, so it carries its own title.
    title = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)
    # The setup time kept clear around this booking, as it was when it was made.
    # Changing a rule later never moves a booking already confirmed.
    buffer_before_minutes = models.PositiveSmallIntegerField(default=0)
    buffer_after_minutes = models.PositiveSmallIntegerField(default=0)
    # Who an item was issued to, when it was handed over without a request.
    holder_name = models.CharField(max_length=150, blank=True)
    holder_department = models.CharField(max_length=150, blank=True)
    # Approved with fewer units free than asked for, by someone allowed to.
    over_capacity = models.BooleanField(default=False)
    override_reason = models.TextField(blank=True)
    override_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="allocations_overridden",
        null=True,
        blank=True,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-starts_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1),
                name="allocation_has_at_least_one_unit",
            ),
        ]
        indexes = [models.Index(fields=["resource", "status"])]

    @property
    def issue_code(self):
        return f"ISS-{self.pk:04d}" if self.pk else ""

    def __str__(self):
        return f"{self.quantity} x {self.resource_id} for {self.ticket_number}"


class SchedulingRule(models.Model):
    """A department's default setup time around its bookings."""

    department = models.OneToOneField(
        Department, on_delete=models.CASCADE, related_name="scheduling_rule"
    )
    buffer_before_minutes = models.PositiveSmallIntegerField(default=30)
    buffer_after_minutes = models.PositiveSmallIntegerField(default=30)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="scheduling_rules_changed",
        null=True,
        blank=True,
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.department}: {self.buffer_before_minutes}/{self.buffer_after_minutes} min"


class WorkOrder(models.Model):
    """A piece of maintenance or facilities work to assign, do and close.

    It may come from an incident or a service request (``ticket_number``) or
    stand alone, such as planned maintenance. It belongs to one department on
    one campus and moves Open, In progress, Completed.
    """

    STATUS_OPEN = "OPEN"
    STATUS_IN_PROGRESS = "IN_PROGRESS"
    STATUS_COMPLETED = "COMPLETED"
    STATUS_CHOICES = (
        (STATUS_OPEN, "Open"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_COMPLETED, "Completed"),
    )

    PRIORITY_LOW = "LOW"
    PRIORITY_NORMAL = "NORMAL"
    PRIORITY_HIGH = "HIGH"
    PRIORITY_URGENT = "URGENT"
    PRIORITY_CHOICES = (
        (PRIORITY_LOW, "Low"),
        (PRIORITY_NORMAL, "Normal"),
        (PRIORITY_HIGH, "High"),
        (PRIORITY_URGENT, "Urgent"),
    )

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="work_orders"
    )
    campus = models.ForeignKey(
        Campus, on_delete=models.PROTECT, related_name="work_orders"
    )
    # Where the work is: "Primary Block", "Room P6".
    location = models.CharField(max_length=150, blank=True)
    priority = models.CharField(
        max_length=10, choices=PRIORITY_CHOICES, default=PRIORITY_NORMAL
    )
    status = models.CharField(
        max_length=12, choices=STATUS_CHOICES, default=STATUS_OPEN
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="work_orders_assigned",
        null=True,
        blank=True,
    )
    # Who does the work when they have no account, or who it was assigned to
    # at the time. Shown on the card.
    assignee_name = models.CharField(max_length=150, blank=True)
    due_date = models.DateField(null=True, blank=True)
    # The incident or service request this work comes from, if any.
    ticket_number = models.CharField(max_length=50, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="work_orders_created",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="work_orders_completed",
        null=True,
        blank=True,
    )
    completion_note = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["department", "campus", "status"])]

    @property
    def code(self):
        return f"WO-{self.pk:04d}" if self.pk else ""

    def __str__(self):
        return f"{self.code} {self.title}"


class WorkOrderEvent(models.Model):
    """One step in a work order's life: who did what, and when."""

    KIND_CREATED = "CREATED"
    KIND_ASSIGNED = "ASSIGNED"
    KIND_EDITED = "EDITED"
    KIND_STARTED = "STARTED"
    KIND_COMPLETED = "COMPLETED"
    KIND_CHOICES = (
        (KIND_CREATED, "Created"),
        (KIND_ASSIGNED, "Assigned"),
        (KIND_EDITED, "Details edited"),
        (KIND_STARTED, "Work started"),
        (KIND_COMPLETED, "Completed"),
    )

    work_order = models.ForeignKey(
        WorkOrder, on_delete=models.CASCADE, related_name="events"
    )
    kind = models.CharField(max_length=12, choices=KIND_CHOICES)
    note = models.TextField(blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="work_order_events",
        null=True,
        blank=True,
    )
    actor_name = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]


# ---------------------------------------------------------------------------
# Multi-role, multi-placement authorization (WP1)
# ---------------------------------------------------------------------------
#
# ISMP used to keep one role, one campus and one department on the profile.
# That cannot describe a person who is a Supervisor on one campus and an
# Action Officer on another, so authority now lives in three tables:
#
#   RoleGrant      -- which roles this person holds at all (from Auth).
#   RolePlacement  -- where each of those roles applies.
#   UserContext    -- which single role and placement selection is active.
#
# The profile's role/campus/department stay for display and for the legacy
# code path while ``ISMP_PLACEMENTS_ENABLED`` is off. They are never the
# authority once the flag is on.
#
# Every invariant that has to survive two concurrent requests is a database
# constraint, not a check in a view: a partial unique index is the only thing
# that can stop two switches racing each other.

SCOPE_SCHOOL = "SCHOOL"
SCOPE_CAMPUS = "CAMPUS"
SCOPE_DEPARTMENT = "DEPARTMENT"
SCOPE_ORGANISATION = "ORGANISATION"
SCOPE_KIND_CHOICES = (
    (SCOPE_SCHOOL, "School"),
    (SCOPE_CAMPUS, "Campus"),
    (SCOPE_DEPARTMENT, "Department"),
    (SCOPE_ORGANISATION, "Organisation"),
)

SELECTION_ONE = "ONE"
SELECTION_ALL = "ALL"
SELECTION_CHOICES = (
    (SELECTION_ONE, "One placement"),
    (SELECTION_ALL, "All placements for this role"),
)

ADMINISTRATOR_ROLE_CODE = "ismp.administrator"


class CampusDepartmentOffering(models.Model):
    """A department that genuinely runs on a campus.

    A placement may only name a campus and a department that appear here, so
    "ICT at Buwaate" is a fact somebody recorded rather than a pair a caller
    made up from two independent claims.
    """

    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="department_offerings",
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="campus_offerings",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Campus department offering"
        verbose_name_plural = "Campus department offerings"
        ordering = ["campus__name", "department__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["campus", "department"],
                name="unique_campus_department_offering",
            )
        ]

    def __str__(self):
        return f"{self.department} at {self.campus}"


class SchoolDepartmentOffering(models.Model):
    """A department that genuinely runs in a school.

    The campus is reached through ``school.campus``, which is why a school
    placement never carries a campus of its own -- a school cannot be moved
    without its placements moving with it.
    """

    school = models.ForeignKey(
        School,
        on_delete=models.PROTECT,
        related_name="department_offerings",
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="school_offerings",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "School department offering"
        verbose_name_plural = "School department offerings"
        ordering = ["school__name", "department__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["school", "department"],
                name="unique_school_department_offering",
            )
        ]

    def __str__(self):
        return f"{self.department} in {self.school}"


class RoleGrant(models.Model):
    """A role Auth says this person holds. The only authority for eligibility.

    Lifecycle is ``revoked_at`` rather than a delete: an audit entry that says
    "Supervisor" has to keep meaning something after the grant is withdrawn.
    """

    SOURCE_AUTH = "AUTH"
    SOURCE_ADMIN = "ADMIN"
    SOURCE_MIGRATION = "MIGRATION"
    SOURCE_CHOICES = (
        (SOURCE_AUTH, "GreenHill Auth"),
        (SOURCE_ADMIN, "Administrator"),
        (SOURCE_MIGRATION, "Data migration"),
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="role_grants",
    )
    role_code = models.CharField(max_length=40)
    source = models.CharField(max_length=12, choices=SOURCE_CHOICES, default=SOURCE_AUTH)
    granted_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=64, blank=True)

    class Meta:
        verbose_name = "Role grant"
        verbose_name_plural = "Role grants"
        ordering = ["user_id", "role_code"]
        indexes = [
            models.Index(fields=["user", "role_code"], name="grant_user_role_idx"),
        ]
        constraints = [
            # One live grant per role. A withdrawn grant may be re-granted
            # later, which is why the row is not simply updated back to live.
            models.UniqueConstraint(
                fields=["user", "role_code"],
                condition=models.Q(revoked_at__isnull=True),
                name="unique_live_grant_per_role",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(revoked_at__isnull=True)
                    | ~models.Q(revocation_reason="")
                ),
                name="grant_revocation_has_reason",
            ),
        ]

    def __str__(self):
        return f"{self.role_code} for {self.user_id}"


class RolePlacement(models.Model):
    """Where a role applies: a school, a campus, a whole department, or ISMP.

    Exactly one of the four shapes is legal, and each names only the columns it
    needs (see ``placement_shape_valid``). The effective department is therefore
    an annotation over the offering, never a stored column -- a generated column
    cannot reach a joined table.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="role_placements",
    )
    role_code = models.CharField(max_length=40)
    scope_kind = models.CharField(max_length=12, choices=SCOPE_KIND_CHOICES)

    # Where the placement came from. Only an AUTH-sourced placement may be
    # withdrawn by a later claims sync; one an administrator created by hand
    # must survive every sign-in.
    source = models.CharField(
        max_length=12,
        choices=RoleGrant.SOURCE_CHOICES,
        default=RoleGrant.SOURCE_AUTH,
    )

    campus = models.ForeignKey(
        Campus,
        on_delete=models.PROTECT,
        related_name="role_placements",
        null=True,
        blank=True,
    )
    school = models.ForeignKey(
        School,
        on_delete=models.PROTECT,
        related_name="role_placements",
        null=True,
        blank=True,
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="role_placements",
        null=True,
        blank=True,
    )
    campus_offering = models.ForeignKey(
        CampusDepartmentOffering,
        on_delete=models.PROTECT,
        related_name="role_placements",
        null=True,
        blank=True,
    )
    school_offering = models.ForeignKey(
        SchoolDepartmentOffering,
        on_delete=models.PROTECT,
        related_name="role_placements",
        null=True,
        blank=True,
    )

    # Exactly one placement per role may be nominated as the default. It is a
    # preference for selection, never a second live context.
    is_default = models.BooleanField(default=False)

    is_active = models.BooleanField(default=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Role placement"
        verbose_name_plural = "Role placements"
        ordering = ["user_id", "role_code", "scope_kind", "id"]
        indexes = [
            models.Index(fields=["user", "role_code"], name="placement_user_role_idx"),
            models.Index(fields=["campus"], name="placement_campus_idx"),
            models.Index(fields=["school"], name="placement_school_idx"),
        ]
        constraints = [
            # A revoked placement is never an active one. Two columns that can
            # disagree are two answers to the same question.
            models.CheckConstraint(
                condition=(
                    models.Q(revoked_at__isnull=True) | models.Q(is_active=False)
                ),
                name="placement_revoked_is_inactive",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(revoked_at__isnull=True)
                    | ~models.Q(revocation_reason="")
                ),
                name="placement_revocation_has_reason",
            ),
            # ORGANISATION: nobody but an Administrator, and no location at all.
            models.CheckConstraint(
                condition=(
                    ~models.Q(scope_kind=SCOPE_ORGANISATION)
                    | (
                        models.Q(role_code=ADMINISTRATOR_ROLE_CODE)
                        & models.Q(campus__isnull=True)
                        & models.Q(school__isnull=True)
                        & models.Q(department__isnull=True)
                        & models.Q(campus_offering__isnull=True)
                        & models.Q(school_offering__isnull=True)
                    )
                ),
                name="placement_organisation_is_admin_only",
            ),
            # SCHOOL: the school offering decides the campus and department.
            models.CheckConstraint(
                condition=(
                    ~models.Q(scope_kind=SCOPE_SCHOOL)
                    | (
                        models.Q(school_offering__isnull=False)
                        & models.Q(campus__isnull=True)
                        & models.Q(department__isnull=True)
                        & models.Q(campus_offering__isnull=True)
                    )
                ),
                name="placement_school_shape",
            ),
            # CAMPUS: the campus offering decides the department.
            models.CheckConstraint(
                condition=(
                    ~models.Q(scope_kind=SCOPE_CAMPUS)
                    | (
                        models.Q(campus_offering__isnull=False)
                        & models.Q(campus__isnull=True)
                        & models.Q(school__isnull=True)
                        & models.Q(department__isnull=True)
                        & models.Q(school_offering__isnull=True)
                    )
                ),
                name="placement_campus_shape",
            ),
            # DEPARTMENT: the department is named outright; there is no campus.
            models.CheckConstraint(
                condition=(
                    ~models.Q(scope_kind=SCOPE_DEPARTMENT)
                    | (
                        models.Q(department__isnull=False)
                        & models.Q(campus__isnull=True)
                        & models.Q(school__isnull=True)
                        & models.Q(campus_offering__isnull=True)
                        & models.Q(school_offering__isnull=True)
                    )
                ),
                name="placement_department_shape",
            ),
            # One live placement per place. Without these a claims sync that
            # ran twice would leave two identical placements, and a person
            # would see the same campus listed twice on the picker.
            models.UniqueConstraint(
                fields=["user", "role_code", "campus_offering"],
                condition=models.Q(
                    revoked_at__isnull=True, scope_kind=SCOPE_CAMPUS
                ),
                name="unique_live_campus_placement",
            ),
            models.UniqueConstraint(
                fields=["user", "role_code", "school_offering"],
                condition=models.Q(
                    revoked_at__isnull=True, scope_kind=SCOPE_SCHOOL
                ),
                name="unique_live_school_placement",
            ),
            models.UniqueConstraint(
                fields=["user", "role_code", "department"],
                condition=models.Q(
                    revoked_at__isnull=True, scope_kind=SCOPE_DEPARTMENT
                ),
                name="unique_live_department_placement",
            ),
            models.UniqueConstraint(
                fields=["user", "role_code"],
                condition=models.Q(
                    revoked_at__isnull=True, scope_kind=SCOPE_ORGANISATION
                ),
                name="unique_live_organisation_placement",
            ),
            # "At most one default per role" is stated above; this is what
            # makes it true.
            models.UniqueConstraint(
                fields=["user", "role_code"],
                condition=models.Q(is_default=True, revoked_at__isnull=True),
                name="unique_default_placement_per_role",
            ),
        ]

    def __str__(self):
        return f"{self.role_code} [{self.scope_kind}] for {self.user_id}"


class UserContext(models.Model):
    """The one role and placement selection an account is operating as.

    Exactly one row per account is live: ``active_context_is_unique`` is a
    partial unique index, which is the only mechanism that holds when two
    switches arrive at the same instant. Every superseded row is kept, revoked,
    because "who was acting as what" has to stay answerable.

    The browser never names a placement. It presents an opaque handle whose
    hash is ``handle_hash``; the row is the authority. A handle that does not
    match the live row means the account switched somewhere else.
    """

    REASON_SWITCHED = "SWITCHED"
    REASON_LOGOUT = "LOGOUT"
    REASON_EXPIRED_IDLE = "EXPIRED_IDLE"
    REASON_EXPIRED_ABSOLUTE = "EXPIRED_ABSOLUTE"
    REASON_REVOKED_GRANT = "REVOKED_GRANT"
    REASON_REVOKED_PLACEMENT = "REVOKED_PLACEMENT"
    REASON_OFFERING_INACTIVE = "OFFERING_INACTIVE"
    REASON_SUPERSEDED = "SUPERSEDED"
    REASON_CHOICES = (
        (REASON_SWITCHED, "Switched"),
        (REASON_LOGOUT, "Signed out"),
        (REASON_EXPIRED_IDLE, "Expired (idle)"),
        (REASON_EXPIRED_ABSOLUTE, "Expired (maximum lifetime)"),
        (REASON_REVOKED_GRANT, "Role grant revoked"),
        (REASON_REVOKED_PLACEMENT, "Placement revoked"),
        (REASON_OFFERING_INACTIVE, "Offering deactivated"),
        (REASON_SUPERSEDED, "Superseded"),
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="contexts",
    )
    role_code = models.CharField(max_length=40)
    selection = models.CharField(
        max_length=8, choices=SELECTION_CHOICES, default=SELECTION_ONE
    )
    placement = models.ForeignKey(
        RolePlacement,
        on_delete=models.PROTECT,
        related_name="contexts",
        null=True,
        blank=True,
    )
    handle_hash = models.CharField(max_length=64, unique=True)

    created_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(default=timezone.now)
    idle_expires_at = models.DateTimeField()
    absolute_expires_at = models.DateTimeField()

    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=64, blank=True)

    class Meta:
        verbose_name = "User context"
        verbose_name_plural = "User contexts"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["user", "revoked_at"], name="context_user_live_idx"),
        ]
        constraints = [
            # The one rule everything else depends on: a person is one thing at
            # a time, whichever tab or device asks.
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(revoked_at__isnull=True),
                name="active_context_is_unique",
            ),
            # ONE names a placement; ALL deliberately names none, because ALL is
            # computed from the live placements at request time and must not
            # freeze a list that a revocation later shrinks.
            models.CheckConstraint(
                condition=(
                    models.Q(selection=SELECTION_ONE, placement__isnull=False)
                    | models.Q(selection=SELECTION_ALL, placement__isnull=True)
                ),
                name="context_selection_shape",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(revoked_at__isnull=True)
                    | ~models.Q(revocation_reason="")
                ),
                name="context_revocation_has_reason",
            ),
            models.CheckConstraint(
                condition=models.Q(absolute_expires_at__gte=models.F("created_at")),
                name="context_absolute_after_created",
            ),
        ]

    def __str__(self):
        return f"{self.role_code}/{self.selection} for {self.user_id}"


class RoleContextSwitch(models.Model):
    """An append-only record of every context change.

    Written by the context service rather than inferred from the revoked rows,
    because a switch and an expiry look identical in ``UserContext`` and only
    one of them was somebody's decision.
    """

    SOURCE_USER = "USER"
    SOURCE_SYSTEM = "SYSTEM"
    SOURCE_AUTO = "AUTO"
    SOURCE_CHOICES = (
        (SOURCE_USER, "Chosen by the person"),
        (SOURCE_SYSTEM, "System or background job"),
        (SOURCE_AUTO, "Selected automatically"),
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="context_switches",
    )
    from_context = models.ForeignKey(
        UserContext,
        on_delete=models.SET_NULL,
        related_name="switched_from",
        null=True,
        blank=True,
    )
    to_context = models.ForeignKey(
        UserContext,
        on_delete=models.SET_NULL,
        related_name="switched_to",
        null=True,
        blank=True,
    )
    role_code = models.CharField(max_length=40, blank=True)
    selection = models.CharField(max_length=8, blank=True)
    placement = models.ForeignKey(
        RolePlacement,
        on_delete=models.SET_NULL,
        related_name="switches",
        null=True,
        blank=True,
    )
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default=SOURCE_USER)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Role context switch"
        verbose_name_plural = "Role context switches"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["user", "created_at"], name="switch_user_created_idx"),
        ]

    def __str__(self):
        return f"{self.role_code} switch for {self.user_id}"
