"""Helpers for resolving the acting user and for backend-owned notifications.

The acting user is always a real, signed-in person: the account their sign-in
(or, in local development, a Django login) identified. The backend never makes
up a user, so the profile, settings, notifications and bin screens only ever
show that person's own data.
"""

import logging

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotAuthenticated

from ismp.campus_queue import PROFILE_SCOPE_FIELDS, QUEUE_ROLES
from ismp.models import (
    AppInfo,
    LegalLink,
    Notification,
    UserProfile,
)

logger = logging.getLogger(__name__)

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
    """The signed-in user making this request.

    There is no fallback account: a request with no signed-in user is refused,
    so nobody ever sees, or acts as, a person they are not.
    """

    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return user
    raise NotAuthenticated("Sign in with GreenHill Auth to access ISMP.")


def owned_tickets_query(request, user):
    """A `Q` matching every ticket that belongs to the signed-in user."""

    return Q(requester=user)


def ensure_profile(user):
    """The user's profile, created from their account details if missing.

    Only what the account itself says is filled in (their name and a default
    role); nothing else is invented.
    """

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


def create_ticket_notification(user, ticket_number, title, category_name):
    """Add the "we received your ticket" notification on submit.

    The ticket is already saved when this runs, so a problem with the
    notification must never turn a stored ticket into a failed request: it is
    logged and skipped, and the person still gets their ticket number.
    """

    notification = None
    try:
        with transaction.atomic():
            notification = Notification.objects.create(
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

    from ismp.requester_email import send_requester_confirmation

    send_requester_confirmation(user, ticket_number, title, category_name)
    return notification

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


def create_reopen_notification(
    user, ticket_number, title, reason, headline=None, detail=None
):
    """Tell someone that the requester reopened a ticket."""
    return Notification.objects.create(
        user=user,
        kind="ticket",
        title=headline or f"Ticket {ticket_number} was reopened",
        message=detail
        or (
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
