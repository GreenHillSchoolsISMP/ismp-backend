"""Where a reopened ticket goes: one tier above whoever resolved it."""

import logging

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from ismp.models import IncidentSlaEscalation, UserProfile
from ismp.sla_escalations import (
    MANUAL_EVENT,
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
)

logger = logging.getLogger(__name__)

TOP_TIER = 3

ROLE_TIER = {
    ROLE_OFFICER: 1,
    ROLE_SUPERVISOR: 2,
    ROLE_DEPARTMENT_HEAD: 3,
    ROLE_ADMINISTRATOR: 3,
}


def resolver_tier(ticket):
    """The tier of whoever held the ticket when it was resolved (Tier 1 if nobody)."""
    if ticket.assigned_to_id is None:
        return 1
    role = (
        UserProfile.objects.filter(user_id=ticket.assigned_to_id)
        .values_list("role", flat=True)
        .first()
    )
    return ROLE_TIER.get(role, 1)


def _users_at_tier(ticket, tier, exclude_ids):
    if tier == 2:
        profiles = UserProfile.objects.filter(
            role=ROLE_SUPERVISOR,
            campus_id=ticket.campus_id,
            department_id=ticket.department_id,
        )
    else:
        profiles = UserProfile.objects.filter(
            Q(role=ROLE_ADMINISTRATOR)
            | Q(role=ROLE_DEPARTMENT_HEAD, department_id=ticket.department_id)
        )
    return list(
        get_user_model()
        .objects.filter(
            pk__in=profiles.values_list("user_id", flat=True),
            is_active=True,
        )
        .exclude(pk__in=exclude_ids)
        .order_by("pk")
    )

def _department_supervisors_anywhere(ticket, exclude_ids):
    """Last resort: the department's supervisors on any campus."""
    profiles = UserProfile.objects.filter(
        role=ROLE_SUPERVISOR,
        department_id=ticket.department_id,
    )
    return list(
        get_user_model()
        .objects.filter(
            pk__in=profiles.values_list("user_id", flat=True),
            is_active=True,
        )
        .exclude(pk__in=exclude_ids)
        .order_by("pk")
    )

def next_tier_recipients(ticket, resolved_at_tier):
    """The tier above the resolver, and the people there to tell.

    If nobody holds that tier for this campus and department, it moves one
    tier up. If even the top tier is empty, the department's supervisors on
    any campus are told, so a reopened ticket never lands where nobody will
    see it.
    """
    tier = min(resolved_at_tier + 1, TOP_TIER)
    exclude = [ticket.requester_id] if ticket.requester_id else []
    while True:
        users = _users_at_tier(ticket, tier, exclude)
        if users:
            return tier, users
        if tier >= TOP_TIER:
            break
        tier += 1

    users = _department_supervisors_anywhere(ticket, exclude)
    if not users:
        logger.warning(
            "Reopened ticket %s has nobody to tell: no supervisor, "
            "department head or administrator is set up for it.",
            getattr(ticket, "ticket_number", None)
            or getattr(ticket, "ticketNumber", ""),
        )
    return TOP_TIER, users

def _name(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    return (profile.full_name if profile is not None else "") or user.get_username()


def record_reopen_escalation(incident, tier, actor, reason, previous_holder=None):
    """The escalation entry that puts the ticket on that tier's list."""
    note = f"Reopened by the requester: {reason}"
    if previous_holder is not None:
        note += f" Last handled by {_name(previous_holder)}."
    escalation, _ = IncidentSlaEscalation.objects.get_or_create(
        incident=incident,
        episode=incident.sla_escalation_episode,
        event_type=MANUAL_EVENT[tier],
        defaults={
            "reason": note,
            "escalated_by": actor,
            "notifications_sent_at": timezone.now(),
        },
    )
    return escalation

def reopen_recipients(ticket, tier_users, previous_holder):
    """The next tier, plus the officer whose fix was rejected."""
    people = {user.pk: user for user in tier_users}
    if (
        previous_holder is not None
        and previous_holder.is_active
        and previous_holder.pk != ticket.requester_id
        and previous_holder.pk not in people
        and not UserProfile.objects.filter(
            user_id=previous_holder.pk, notify_ticket_updates=False
        ).exists()
    ):
        people[previous_holder.pk] = previous_holder
    return list(people.values())