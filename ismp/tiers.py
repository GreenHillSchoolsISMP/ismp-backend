"""The three tiers of a ticket.

Tier 1 is the active Action Officers of the ticket's campus and department,
Tier 2 the active Department Supervisors of that campus and department, and
Tier 3 the active Department Head of the department (every campus).
"""

import logging

from ismp.campus_queue import (
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
)
from ismp.models import Notification, UserProfile

logger = logging.getLogger(__name__)

INCIDENT = "incident"


def _user_ids(role, department_id, campus_id=None):
    profiles = UserProfile.objects.filter(
        role=role, department_id=department_id, user__is_active=True
    )
    if campus_id is not None:
        profiles = profiles.filter(campus_id=campus_id)
    return set(profiles.values_list("user_id", flat=True))


def oversight_user_ids(ticket):
    """Tier 2 and tier 3: the supervisors and the department head."""
    ids = set()
    if ticket.department_id is None:
        return ids
    if ticket.campus_id is not None:
        ids |= _user_ids(ROLE_SUPERVISOR, ticket.department_id, ticket.campus_id)
    ids |= _user_ids(ROLE_DEPARTMENT_HEAD, ticket.department_id)
    return ids


def tier_user_ids(ticket):
    """Everyone in the three tiers of a ticket."""
    ids = oversight_user_ids(ticket)
    if ticket.department_id is not None and ticket.campus_id is not None:
        ids |= _user_ids(ROLE_OFFICER, ticket.department_id, ticket.campus_id)
    return ids


def _name(user):
    profile = getattr(user, "profile", None)
    return (profile.full_name if profile is not None else "") or user.get_username()


def notify_new_ticket(kind, ticket):
    """Tell the supervisors and the department head a ticket has arrived.

    Officers are already told by auto-assignment, so they are not told twice.
    It never raises: a problem here must not fail a ticket that is saved.
    """
    try:
        recipients = oversight_user_ids(ticket)
        recipients.discard(ticket.requester_id)
        if not recipients:
            return
        is_incident = kind == INCIDENT
        number = ticket.ticket_number if is_incident else ticket.ticketNumber
        title = ticket.title if is_incident else (ticket.title or ticket.category)
        label = "incident" if is_incident else "service request"
        if ticket.assigned_to_id:
            detail = (
                f"It was assigned automatically to {_name(ticket.assigned_to)}, "
                "who has not accepted it yet. Any officer, supervisor or head "
                "of this department can pick it up."
            )
        elif ticket.status == "PENDING_APPROVAL":
            detail = "It is waiting for approval."
        else:
            detail = (
                "Nobody has picked it up yet. Any officer, supervisor or head "
                "of this department can pick it up."
            )
        Notification.objects.bulk_create(
            [
                Notification(
                    user_id=user_id,
                    kind="ticket",
                    title=f"New {label} {number}",
                    message=f'"{title}" has been submitted. {detail}',
                    ticket_number=number,
                )
                for user_id in sorted(recipients)
            ]
        )
    except Exception:
        logger.exception("The new-ticket notice could not be sent.")
