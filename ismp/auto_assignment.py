"""Auto-assignment of new tickets to an officer in the ticket's campus.

Runs right after a ticket is saved, once DH-02 routing has settled its
campus. Tickets are handled per campus and per department, so the eligible
officers are the active Campus Action Officers whose profile has the
ticket's campus and department (set by the authentication team).

The officer with the fewest active tickets is tagged; ties go to the
earliest account. Auto-assignment tags an officer, it does not lock the
ticket: the ticket stays unaccepted with ``auto_assigned`` set, so any
officer in the same campus and department can still take it over. When no
officer is eligible, the ticket stays in the DH-02 default queue.
"""

import logging

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from ismp.audit import record_audit
from ismp.campus_queue import ROLE_OFFICER
from ismp.models import (
    Incident,
    Notification,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.ticket_assignment import ACTIVE_WORKLOAD_STATUSES
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE, UPDATED_FIELD

logger = logging.getLogger(__name__)

NO_RESOLVER_REASON = (
    "No active Campus Action Officer is set for this campus and department. "
    "The ticket stays in the department queue."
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


def _eligible_profiles(ticket):
    return UserProfile.objects.filter(
        role=ROLE_OFFICER,
        campus_id=ticket.campus_id,
        department_id=ticket.department_id,
        user__is_active=True,
    ).select_related("user")


def _workloads(user_ids):
    """Active ticket count per officer, incidents and service requests."""
    incident_counts = dict(
        Incident.objects.filter(
            assigned_to_id__in=user_ids,
            status__in=ACTIVE_WORKLOAD_STATUSES[KIND_INCIDENT],
            deleted_at__isnull=True,
        )
        .values("assigned_to_id")
        .annotate(total=Count("pk"))
        .values_list("assigned_to_id", "total")
    )
    service_counts = dict(
        ServiceRequest.objects.filter(
            assigned_to_id__in=user_ids,
            ticket_type="SERVICE",
            status__in=ACTIVE_WORKLOAD_STATUSES[KIND_SERVICE],
            deleted_at__isnull=True,
        )
        .values("assigned_to_id")
        .annotate(total=Count("pk"))
        .values_list("assigned_to_id", "total")
    )
    return {
        user_id: incident_counts.get(user_id, 0)
        + service_counts.get(user_id, 0)
        for user_id in user_ids
    }


def pick_officer(ticket):
    """Return (officer, active_tickets, pool_size), or None if nobody fits."""
    if not ticket.campus_id or not ticket.department_id:
        return None

    profiles = list(_eligible_profiles(ticket))
    if not profiles:
        return None

    loads = _workloads([profile.user_id for profile in profiles])
    chosen = min(
        profiles, key=lambda profile: (loads[profile.user_id], profile.user_id)
    )
    return chosen.user, loads[chosen.user_id], len(profiles)


def _reason(ticket, load, pool_size):
    place = f"{ticket.campus.name}, {ticket.department.name}"
    if pool_size == 1:
        return f"Auto-assigned to the only active officer at {place}."
    return (
        "Auto-assigned to the officer with the fewest active tickets "
        f"({load}) among {pool_size} officers at {place}."
    )


def _notify(kind, ticket, officer):
    number = _number(kind, ticket)
    title = _title(kind, ticket)
    profile = getattr(officer, "profile", None)
    officer_name = (
        profile.full_name if profile is not None else ""
    ) or officer.get_username()

    Notification.objects.create(
        user=officer,
        kind="ticket",
        title=f"Ticket {number} was assigned to you",
        message=(
            f'"{title}" was automatically assigned to you. '
            "Open it and accept it to start work."
        ),
        ticket_number=number,
    )

    # The rest of the campus and department team is told, so someone else
    # can pick the ticket up if the officer is not available.
    teammates = UserProfile.objects.filter(
        role=ROLE_OFFICER,
        campus_id=ticket.campus_id,
        department_id=ticket.department_id,
        user__is_active=True,
    ).exclude(user_id=officer.pk)
    Notification.objects.bulk_create(
        [
            Notification(
                user_id=profile.user_id,
                kind="ticket",
                title=f"Ticket {number} was tagged to {officer_name}",
                message=(
                    f'"{title}" was automatically assigned to '
                    f"{officer_name}. It is still open if you can pick "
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
    picked = pick_officer(ticket)

    if picked is None:
        model.objects.filter(pk=ticket.pk, assigned_to__isnull=True).update(
            routing_reason=NO_RESOLVER_REASON
        )
        ticket.routing_reason = NO_RESOLVER_REASON
        return None

    officer, load, pool_size = picked
    reason = _reason(ticket, load, pool_size)
    now = timezone.now()

    with transaction.atomic():
        updated = model.objects.filter(
            pk=ticket.pk, assigned_to__isnull=True
        ).update(
            assigned_to=officer,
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
            new_value=officer.get_username(),
            reason=reason,
        )
        _notify(kind, ticket, officer)

    return officer


def auto_assign(kind, ticket):
    """Tag the least-loaded officer on a new ticket.

    Returns the officer, or None when the ticket stays in the department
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