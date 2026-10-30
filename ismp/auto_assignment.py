"""Auto-assignment of new tickets to the responsible resolver.

Runs right after a ticket is saved, once DH-02 routing has settled its
campus. Tickets are handled per campus and per department, so only
responsibilities for the ticket's own campus and department are considered.

Auto-assignment tags a resolver; it does not lock the ticket. The ticket
stays unaccepted with ``auto_assigned`` set, so any officer in the same
campus and department can still take it over by self-assigning. When no
resolver is responsible, the ticket stays in the DH-02 default queue.
"""

import logging

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ismp.audit import record_audit
from ismp.campus_queue import ROLE_OFFICER
from ismp.models import (
    Incident,
    Notification,
    ResolverResponsibility,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE, UPDATED_FIELD

logger = logging.getLogger(__name__)

NO_RESOLVER_REASON = (
    "No responsible resolver is set for this campus and department. "
    "The ticket stays in the department queue."
)

_DEPARTMENT_WIDE = Q(
    category__isnull=True,
    subcategory__isnull=True,
    service__isnull=True,
)


def _model_for(kind):
    return Incident if kind == KIND_INCIDENT else ServiceRequest


def _title(kind, ticket):
    if kind == KIND_INCIDENT:
        return ticket.title
    return ticket.title or ticket.category


def _number(kind, ticket):
    return (
        ticket.ticket_number if kind == KIND_INCIDENT else ticket.ticketNumber
    )


def _levels(kind, ticket):
    """Match levels from most to least specific, as (label, filter)."""
    if kind == KIND_INCIDENT:
        levels = [
            (
                "subcategory",
                Q(subcategory_id=ticket.subcategory_id, service__isnull=True),
            ),
            (
                "category",
                Q(
                    category_id=ticket.category_id,
                    subcategory__isnull=True,
                    service__isnull=True,
                ),
            ),
        ]
    else:
        levels = []
        if ticket.service_id:
            levels.append(
                (
                    "service",
                    Q(
                        service_id=ticket.service_id,
                        category__isnull=True,
                        subcategory__isnull=True,
                    ),
                )
            )
    levels.append(("department", _DEPARTMENT_WIDE))
    return levels


def find_responsibility(kind, ticket):
    """Return (level, responsibility) for the best match, or None."""
    if not ticket.campus_id or not ticket.department_id:
        return None

    # The profile checks guard against an officer who moved campus or
    # department after the responsibility was created.
    candidates = ResolverResponsibility.objects.filter(
        is_active=True,
        campus_id=ticket.campus_id,
        department_id=ticket.department_id,
        resolver__is_active=True,
        resolver__profile__role=ROLE_OFFICER,
        resolver__profile__campus_id=ticket.campus_id,
        resolver__profile__department_id=ticket.department_id,
    ).select_related("resolver", "campus", "department")

    for level, condition in _levels(kind, ticket):
        match = candidates.filter(condition).order_by("priority", "id").first()
        if match is not None:
            return level, match
    return None


def _reason(level, responsibility):
    return (
        f"Auto-assigned using the {level} responsibility for "
        f"{responsibility.campus.name}, {responsibility.department.name} "
        f"(priority {responsibility.priority})."
    )


def _notify(kind, ticket, resolver):
    number = _number(kind, ticket)
    title = _title(kind, ticket)
    resolver_name = resolver.profile.full_name or resolver.get_username()

    Notification.objects.create(
        user=resolver,
        kind="ticket",
        title=f"Ticket {number} was assigned to you",
        message=(
            f'"{title}" was automatically assigned to you. '
            "Open it and accept it to start work."
        ),
        ticket_number=number,
    )

    # The rest of the campus and department team is told, so someone else
    # can pick the ticket up if the resolver is not available.
    teammates = UserProfile.objects.filter(
        role=ROLE_OFFICER,
        campus_id=ticket.campus_id,
        department_id=ticket.department_id,
        user__is_active=True,
    ).exclude(user_id=resolver.pk)
    Notification.objects.bulk_create(
        [
            Notification(
                user_id=profile.user_id,
                kind="ticket",
                title=f"Ticket {number} was tagged to {resolver_name}",
                message=(
                    f'"{title}" was automatically assigned to '
                    f"{resolver_name}. It is still open if you can pick "
                    "it up."
                ),
                ticket_number=number,
            )
            for profile in teammates
        ]
    )


def _auto_assign(kind, ticket):
    # Legacy INCIDENT rows in ServiceRequest are copies of Incident tickets.
    if kind == KIND_SERVICE and ticket.ticket_type != "SERVICE":
        return None
    if ticket.assigned_to_id:
        return None

    model = _model_for(kind)
    found = find_responsibility(kind, ticket)

    if found is None:
        model.objects.filter(pk=ticket.pk, assigned_to__isnull=True).update(
            routing_reason=NO_RESOLVER_REASON
        )
        ticket.routing_reason = NO_RESOLVER_REASON
        return None

    level, responsibility = found
    resolver = responsibility.resolver
    reason = _reason(level, responsibility)
    now = timezone.now()

    with transaction.atomic():
        updated = model.objects.filter(
            pk=ticket.pk, assigned_to__isnull=True
        ).update(
            assigned_to=resolver,
            auto_assigned=True,
            routing_reason=reason,
            accepted_at=None,
            **{UPDATED_FIELD[kind]: now},
        )
        if not updated:
            return None

        ticket.refresh_from_db()
        record_audit(
            kind,
            ticket,
            None,
            TicketAuditEntry.ACTION_AUTO_ASSIGNED,
            field="assigned_to",
            new_value=resolver.get_username(),
            reason=reason,
        )
        _notify(kind, ticket, resolver)

    return resolver


def auto_assign(kind, ticket):
    """Tag the responsible resolver on a new ticket.

    Returns the resolver, or None when the ticket stays in the department
    queue. Never raises: a failure here must not stop a ticket from being
    created, so it is logged and the ticket is left as it was.
    """
    try:
        return _auto_assign(kind, ticket)
    except Exception:
        logger.exception(
            "Auto-assignment failed for %s ticket %s", kind, ticket.pk
        )
        return None