"""Helpers for resolving the acting user and for backend-owned notifications.

The ISMP frontend has no sign-in screen yet, so every request needs a stable
"acting user". `get_default_user()` creates (once) the demo account that the
app belongs to and attaches a `UserProfile`, its seeded devices and its seeded
notifications. Everything the profile, settings, notifications and bin screens
need therefore has a real backend row to read back.
"""

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotAuthenticated

from ismp.campus_queue import PROFILE_SCOPE_FIELDS, QUEUE_ROLES
from ismp.models import (
    AppInfo,
    Campus,
    Department,
    LegalLink,
    Notification,
    UserProfile,
    UserSession,
)

logger = logging.getLogger(__name__)

DEMO_USERNAME = "okello.john"
DEMO_EMAIL = "okello.john@greenhill.edu"

DEFAULT_APP_INFO = {
    "application": "GreenHill ISMP",
    "version": "1.4.0",
    "build": "2026.10.12",
    "environment": "Production",
    "support_email": "support@greenhill.edu",
}

DEFAULT_LEGAL_LINKS = [
    {
        "label": "Terms of use",
        "description": "Rules for using the school service desk",
        "url": "/faqs",
        "icon": "book-open",
        "position": 0,
    },
    {
        "label": "Privacy notice",
        "description": "How we store your report details",
        "url": "/faqs",
        "icon": "shield-check",
        "position": 1,
    },
    {
        "label": "Open-source licences",
        "description": "Libraries that power ISMP",
        "url": "/faqs",
        "icon": "info",
        "position": 2,
    },
]

DEFAULT_SESSIONS = [
    {
        "device": "Chrome",
        "network": "GreenHill Kibuli Campus network",
        "is_current": True,
    },
    {
        "device": "Safari on iPhone",
        "network": "Mobile data",
        "is_current": False,
    },
]

DEFAULT_NOTIFICATIONS = [
    {
        "kind": "announcement",
        "title": "Welcome to the GreenHill service desk",
        "message": (
            "Report an incident or request a service and track everything "
            "from the Requests page."
        ),
        "read": False,
    },
    {
        "kind": "reminder",
        "title": "Weekly tickets digest",
        "message": (
            "Your campus facilities team reviews open tickets every Friday "
            "afternoon."
        ),
        "read": False,
    },
    {
        "kind": "ticket",
        "title": "Your first ticket will appear here",
        "message": (
            "Once you submit a report we will send updates straight to this "
            "page."
        ),
        "read": True,
    },
]


def ensure_app_info():
    """Create the singleton app-info row and its legal links if missing."""

    app_info, _ = AppInfo.objects.get_or_create(
        key="default",
        defaults=DEFAULT_APP_INFO,
    )

    for link in DEFAULT_LEGAL_LINKS:
        LegalLink.objects.get_or_create(
            app_info=app_info,
            label=link["label"],
            defaults={
                "description": link["description"],
                "url": link["url"],
                "icon": link["icon"],
                "position": link["position"],
            },
        )

    return app_info


def current_user(request):
    """The authenticated user, or the demo account when auth is not enforced."""

    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return user
    if settings.ISMP_AUTH_ENFORCED:
        raise NotAuthenticated("Sign in with GreenHill Auth to access ISMP.")
    return get_default_user()


def owned_tickets_query(request, user):
    """A `Q` matching every ticket that belongs to the acting user.

    ISMP has no sign-in screen, so an incident can be submitted before an owner
    is recorded (`requester=None`). Those tickets still belong to the shared
    demo account, otherwise the Requests page and the bin would silently lose
    everything the user just submitted.
    """

    request_user = getattr(request, "user", None)
    if request_user is not None and request_user.is_authenticated:
        return Q(requester=user)

    return Q(requester=user) | Q(requester__isnull=True)


def get_default_user():
    """Return the app's demo user, creating it with seeded content."""

    user_model = get_user_model()

    user, created = user_model.objects.get_or_create(
        username=DEMO_USERNAME,
        defaults={
            "email": DEMO_EMAIL,
            "first_name": "Okello",
            "last_name": "John",
            "is_staff": False,
            "is_active": True,
        },
    )

    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])

    ensure_profile(user)
    return user


def ensure_profile(user):
    """Ensure a profile exists, seeding demo content only in legacy mode."""

    if settings.ISMP_AUTH_ENFORCED:
        profile, _created = UserProfile.objects.get_or_create(
            user=user,
            defaults={
                "full_name": (
                    f"{user.first_name} {user.last_name}".strip()
                    or user.get_username()
                ),
                "role": "Staff",
            },
        )
        return profile

    campus = Campus.objects.filter(name__icontains="Kibuli").first()
    if campus is None:
        campus = Campus.objects.first()

    department = Department.objects.filter(name="Administration").first()
    if department is None:
        department = Department.objects.first()

    profile, created = UserProfile.objects.get_or_create(
        user=user,
        defaults={
            "full_name": (
                f"{user.first_name} {user.last_name}".strip()
                or user.get_username()
            ),
            "phone": "+256 72 000 0000",
            "role": "Staff",
            "bio": "Front office coordinator at GreenHill Schools.",
            "campus": campus,
            "department": department,
            "last_login_at": timezone.now(),
            "password_changed_at": timezone.now(),
        },
    )

    if created:
        seed_sessions(user)
        seed_notifications(user)

    return profile


def seed_sessions(user):
    """Create the device list shown in Settings."""

    for session in DEFAULT_SESSIONS:
        UserSession.objects.get_or_create(
            user=user,
            device=session["device"],
            defaults={
                "network": session["network"],
                "is_current": session["is_current"],
                "last_active": timezone.now(),
            },
        )


def seed_notifications(user):
    """Create the starter notifications for a brand new profile."""

    for notification in DEFAULT_NOTIFICATIONS:
        Notification.objects.get_or_create(
            user=user,
            title=notification["title"],
            defaults={
                "kind": notification["kind"],
                "message": notification["message"],
                "read": notification["read"],
            },
        )


def create_ticket_notification(user, ticket_number, title, category_name):
    """Add the "we received your ticket" notification on submit.

    The ticket is already saved when this runs, so a problem with the
    notification must never turn a stored ticket into a failed request: it is
    logged and skipped, and the person still gets their ticket number.
    """

    try:
        with transaction.atomic():
            return Notification.objects.create(
                user=user,
                kind="ticket",
                title=f"Ticket {ticket_number} received",
                message=(
                    f'We received "{title}" and routed it to {category_name}. '
                    "You can track it any time."
                ),
                ticket_number=ticket_number or "",
            )
    except Exception:  
        logger.exception(
            "The notification for ticket %s could not be saved.", ticket_number
        )
        return None

def create_status_notification(
    user,
    ticket_number,
    title,
    status_label,
    resolution_summary="",
    transition_at=None,
):
    """Tell a requester that their ticket moved to a new status."""

    message = f'"{title}" is now {status_label}.'
    if resolution_summary:
        message += f" Resolution: {resolution_summary}"

    notification = Notification.objects.create(
        user=user,
        kind="ticket",
        title=f"Ticket {ticket_number} is now {status_label}",
        message=message,
        ticket_number=ticket_number or "",
    )
    if transition_at is not None:
        Notification.objects.filter(pk=notification.pk).update(
            created_at=transition_at
        )
        notification.created_at = transition_at
    return notification

def create_closure_reminder_notification(
    user, ticket_number, title, deadline
):
    """Remind a requester that a resolved ticket is about to close."""

    when = timezone.localtime(deadline).strftime("%d %b %Y, %H:%M")
    return Notification.objects.create(
        user=user,
        kind="reminder",
        title=f"Ticket {ticket_number} will close soon",
        message=(
            f'"{title}" was resolved and is waiting for your confirmation. '
            f"If we do not hear from you it will close automatically on "
            f"{when}. Reopen it if the problem is not fixed."
        ),
        ticket_number=ticket_number or "",
    )


def create_closure_notification(user, ticket_number, title, auto=False):
    """Tell a requester that their ticket has been closed."""

    if auto:
        message = (
            f'"{title}" was closed automatically because we did not hear '
            "back within 48 hours of it being resolved."
        )
    else:
        message = f'"{title}" is now Closed.'
    return Notification.objects.create(
        user=user,
        kind="ticket",
        title=f"Ticket {ticket_number} is now Closed",
        message=message,
        ticket_number=ticket_number or "",
    )


def create_reopen_notification(user, ticket_number, title, reason):
    """Tell a resolver that the requester reopened their ticket."""
    return Notification.objects.create(
        user=user,
        kind="ticket",
        title=f"Ticket {ticket_number} was reopened",
        message=(
            f'"{title}" was reopened by the requester. '
            f"Reason: {reason}"
        ),
        ticket_number=ticket_number or "",
    )


def create_sla_escalation_notification(user, escalation):
    """Create one in-app alert per recipient and SLA escalation event."""

    incident = escalation.incident
    event_label = escalation.get_event_type_display()
    if escalation.event_type in {
        "TIER2_OVERDUE",
        "TIER3_OVERDUE",
        "TIER2_ELAPSED",
        "TIER3_ELAPSED",
        "UNPICKED",
        "MANUAL_TIER2",
        "MANUAL_TIER3",
    }:
        if escalation.event_type == "UNPICKED":
            reason = "the ticket has not been picked up"
        elif escalation.event_type in {"MANUAL_TIER2", "MANUAL_TIER3"}:
            who = escalation.escalated_by
            name = (
                (who.get_full_name() or who.get_username())
                if who is not None
                else "a team member"
            )
            reason = (
                f"it was escalated manually by {name}: {escalation.reason}"
            )
        elif escalation.event_type in {"TIER2_ELAPSED", "TIER3_ELAPSED"}:
            reason = "the ticket is still unresolved"
        else:
            reason = "the ticket is overdue"

        message = (
            f'"{incident.title}" ({incident.ticket_number}) reached '
            f"Tier {escalation.tier}: {reason}."
        )
        if incident.sla_due_at is not None:
            message += f" SLA deadline: {incident.sla_due_at.isoformat()}."
        title = (
            f"Incident {incident.ticket_number} escalated to "
            f"Tier {escalation.tier}"
        )
    else:
        title = f"Incident {incident.ticket_number} SLA {event_label}"
        message = (
            f'"{incident.title}" ({incident.ticket_number}) is '
            f"{event_label.lower()}. SLA deadline: "
            f"{incident.sla_due_at.isoformat()}."
        )
    return Notification.objects.get_or_create(
        sla_escalation=escalation,
        user=user,
        defaults={
            "kind": "ticket",
            "title": title,
            "message": message,
            "ticket_number": incident.ticket_number,
        },
    )

def create_approval_request_notification(
    user, ticket_number, ticket_title, item, quantity, estimated_cost,
    requested_by,
):
    """Tell a Campus Lead that a purchase requisition needs a decision."""

    message = (
        f"{requested_by} needs approval to buy {quantity} x {item} "
        f"(estimated cost {estimated_cost:,.2f}) for \"{ticket_title}\"."
    )

    return Notification.objects.create(
        user=user,
        kind="ticket",
        title=f"Approval needed for ticket {ticket_number}",
        message=message,
        ticket_number=ticket_number or "",
    )


def create_requisition_decision_notification(
    user, ticket_number, requisition_id, item, estimated_cost, decision,
    reason="",
):
    """Tell the technician who raised a requisition about its decision."""

    message = (
        f"Requisition #{requisition_id} for {item} "
        f"(estimated cost {estimated_cost:,.2f}) was {decision.lower()}."
    )
    if reason:
        message += f" Reason: {reason}"

    return Notification.objects.create(
        user=user,
        kind="ticket",
        title=f"Requisition #{requisition_id} {decision.lower()}",
        message=message,
        ticket_number=ticket_number or "",
    )


def forbidden_profile_changes(profile, data):
    """Field errors for a profile update that would grant or move access.

    ``data`` is the validated update. Returns a dict of errors, empty when the
    update is allowed. Values that are not changing are always allowed, so a
    form that resubmits every field still works.

    - Nobody can give themselves a queue role (or Administrator) through the
      profile endpoint; an administrator assigns those.
    - Someone who already holds a queue role cannot change their own role,
      campus or department, because those decide what they can see.
    """

    errors = {}

    new_role = data.get("role")
    if new_role in QUEUE_ROLES and new_role != profile.role:
        errors["role"] = ["This role can only be assigned by an administrator."]

    if profile.role in QUEUE_ROLES:
        for field in PROFILE_SCOPE_FIELDS:
            if field in data and data[field] != getattr(profile, field):
                errors[field] = [
                    (
                    "Your role, campus and department can only be changed "
                    "by an administrator."
                    )
                ]

    return errors
