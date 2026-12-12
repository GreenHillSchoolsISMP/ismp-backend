"""Auto-assignment of new tickets to an officer in the ticket's campus.

Runs right after a ticket is saved, once DH-02 routing has settled its
campus. Tickets are handled per campus and per department, so the pool is
the active Action Officers whose profile has the ticket's campus and
department (set by the authentication team).

Within the pool, officers who marked themselves unavailable, and officers at
their ticket cap, are skipped. The department's configured method chooses
among the rest: either the least-loaded officer (ties go to the earliest
account) or the next officer in that campus's persisted rotation. Tagging
does not lock the ticket: it stays unaccepted with ``auto_assigned`` set, so
any officer in the pool can still take it over.

If the pool has officers but none can take the ticket, it stays Open and
unassigned and is suggested for the whole pool. If the pool is empty, it
stays in the DH-02 default queue.
"""

import logging

from django.db import IntegrityError, transaction
from django.db.models import Count, F
from django.utils import timezone

from ismp.audit import record_audit
from ismp.campus_queue import ROLE_OFFICER
from ismp.models import (
    Department,
    DepartmentAssignmentRotation,
    Incident,
    Notification,
    ResolverAvailability,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.suggestions import set_suggested
from ismp.ticket_assignment import ACTIVE_WORKLOAD_STATUSES
from ismp.ticket_status import KIND_INCIDENT, KIND_SERVICE, UPDATED_FIELD

logger = logging.getLogger(__name__)

NO_RESOLVER_REASON = (
    "No active Action Officer is set for this campus and department. "
    "The ticket stays in the department queue."
)


def model_for(kind):
    return Incident if kind == KIND_INCIDENT else ServiceRequest


def ticket_title(kind, ticket):
    if kind == KIND_INCIDENT:
        return ticket.title
    return ticket.title or ticket.category


def ticket_number(kind, ticket):
    return (
        ticket.ticket_number if kind == KIND_INCIDENT else ticket.ticketNumber
    )


def pool_profiles(ticket):
    """Active officers of the ticket's campus and department.

    Whoever raised the ticket is left out: nobody works their own ticket.
    """
    if not ticket.campus_id or not ticket.department_id:
        return UserProfile.objects.none()
    profiles = UserProfile.objects.filter(
        role=ROLE_OFFICER,
        campus_id=ticket.campus_id,
        department_id=ticket.department_id,
        user__is_active=True,
    )
    if ticket.requester_id is not None:
        profiles = profiles.exclude(user_id=ticket.requester_id)
    return profiles.select_related("user").order_by("user_id")


def active_ticket_counts(user_ids):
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


def _can_take(user_id, load, settings_by_user):
    """An officer with no settings row is available with no cap."""
    row = settings_by_user.get(user_id)
    if row is None:
        return True
    if not row.is_available:
        return False
    return row.ticket_cap is None or load < row.ticket_cap


def eligible_officers(pool):
    """Return eligible profiles, their workloads, and skipped count."""
    if not pool:
        return [], {}, 0

    user_ids = [profile.user_id for profile in pool]
    loads = active_ticket_counts(user_ids)
    settings_by_user = {
        row.user_id: row
        for row in ResolverAvailability.objects.filter(user_id__in=user_ids)
    }
    eligible = [
        profile
        for profile in pool
        if _can_take(profile.user_id, loads[profile.user_id], settings_by_user)
    ]
    return eligible, loads, len(pool) - len(eligible)


def pick_officer(ticket, pool):
    """Return (officer, active_tickets, eligible, skipped), or None."""
    eligible, loads, skipped = eligible_officers(pool)
    if not eligible:
        return None

    chosen = min(
        eligible,
        key=lambda profile: (loads[profile.user_id], profile.user_id),
    )
    return (
        chosen.user,
        loads[chosen.user_id],
        len(eligible),
        skipped,
    )


def pick_next_officer(pool, last_resolver_id, loads):
    """Return the next eligible profile after the persisted resolver ID."""
    if not pool:
        return None
    return next(
        (
            profile
            for profile in pool
            if profile.user_id > (last_resolver_id or 0)
        ),
        pool[0],
    )


def _reason(ticket, load, eligible, skipped):
    place = f"{ticket.campus.name}, {ticket.department.name}"
    if eligible == 1 and not skipped:
        text = f"Auto-assigned to the only active officer at {place}."
    elif eligible == 1:
        text = f"Auto-assigned to the only officer who can take it at {place}."
    else:
        text = (
            "Auto-assigned to the officer with the fewest active tickets "
            f"({load}) among {eligible} officers at {place}."
        )
    if skipped:
        plural = "s" if skipped != 1 else ""
        text += (
            f" {skipped} other officer{plural} skipped "
            "(unavailable or at their ticket cap)."
        )
    return text


def _round_robin_reason(ticket, load, eligible, skipped):
    place = f"{ticket.campus.name}, {ticket.department.name}"
    if eligible == 1 and not skipped:
        text = f"Auto-assigned to the only active officer at {place}."
    elif eligible == 1:
        text = f"Auto-assigned to the only officer who can take it at {place}."
    else:
        text = (
            "Auto-assigned in round-robin order "
            f"({load} active tickets) among {eligible} eligible officers "
            f"at {place}."
        )
    if skipped:
        plural = "s" if skipped != 1 else ""
        text += (
            f" {skipped} other officer{plural} skipped "
            "(unavailable or at their ticket cap)."
        )
    return text


def _waiting_reason(ticket, pool_size):
    place = f"{ticket.campus.name}, {ticket.department.name}"
    plural = "s" if pool_size != 1 else ""
    return (
        f"No officer at {place} can take this ticket right now "
        "(unavailable or at their ticket cap). "
        f"It is suggested for {pool_size} officer{plural} there."
    )


def notify_suggested(kind, ticket, profiles, why):
    """Tell the suggested officers a ticket is waiting for someone."""
    if not profiles:
        return
    number = ticket_number(kind, ticket)
    title = ticket_title(kind, ticket)
    Notification.objects.bulk_create(
        [
            Notification(
                user_id=profile.user_id,
                kind="ticket",
                title=f"Ticket {number} is waiting for someone to pick it up",
                message=f'"{title}" {why} It is suggested for you.',
                ticket_number=number,
            )
            for profile in profiles
        ]
    )


def _notify_tagged(kind, ticket, officer, pool):
    number = ticket_number(kind, ticket)
    title = ticket_title(kind, ticket)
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

    # The rest of the pool is told, so someone else can pick the ticket up
    # if the officer is not available.
    Notification.objects.bulk_create(
        [
            Notification(
                user_id=teammate.user_id,
                kind="ticket",
                title=f"Ticket {number} was tagged to {officer_name}",
                message=(
                    f'"{title}" was automatically assigned to '
                    f"{officer_name}. It is still open if you can pick "
                    "it up."
                ),
                ticket_number=number,
            )
            for teammate in pool
            if teammate.user_id != officer.pk
        ]
    )


def _get_locked_rotation(department_id, campus_id):
    lookup = {
        "department_id": department_id,
        "campus_id": campus_id,
    }
    rotation_model = DepartmentAssignmentRotation
    try:
        return rotation_model.objects.select_for_update().get(**lookup)
    except rotation_model.DoesNotExist:
        try:
            with transaction.atomic():
                rotation_model.objects.create(**lookup)
        except IntegrityError as error:
            try:
                return rotation_model.objects.select_for_update().get(
                    **lookup
                )
            except rotation_model.DoesNotExist:
                raise error
        return rotation_model.objects.select_for_update().get(**lookup)


def _tag_ticket(kind, ticket, model, officer, reason, pool, now):
    updated = model.objects.filter(
        pk=ticket.pk,
        assigned_to__isnull=True,
    ).update(
        assigned_to=officer,
        auto_assigned=True,
        routing_reason=reason,
        accepted_at=None,
        **(
            {
                "unpicked_since": now,
                "unpicked_episode": F("unpicked_episode") + 1,
            }
        ),
        **{UPDATED_FIELD[kind]: now},
    )
    if not updated:
        return False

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
    _notify_tagged(kind, ticket, officer, pool)
    return True


def _leave_unassigned(kind, ticket, pool):
    """Nobody in the pool can take the ticket: keep it open and suggest it."""
    reason = _waiting_reason(ticket, len(pool))
    with transaction.atomic():
        updated = model_for(kind).objects.filter(
            pk=ticket.pk, assigned_to__isnull=True
        ).update(routing_reason=reason)
        if not updated:
            return
        ticket.routing_reason = reason
        set_suggested(ticket, [profile.user_id for profile in pool])
        notify_suggested(
            kind,
            ticket,
            pool,
            "could not be assigned automatically because no officer can "
            "take it right now.",
        )


def _auto_assign(kind, ticket):
    # Legacy INCIDENT rows in ServiceRequest are copies of Incident tickets.
    if kind == KIND_SERVICE and ticket.ticket_type != "SERVICE":
        return None
    if ticket.assigned_to_id:
        return None

    model = model_for(kind)
    pool = list(pool_profiles(ticket))

    if not pool:
        model.objects.filter(pk=ticket.pk, assigned_to__isnull=True).update(
            routing_reason=NO_RESOLVER_REASON
        )
        ticket.routing_reason = NO_RESOLVER_REASON
        return None

    assignment_method = Department.objects.values_list(
        "assignment_method",
        flat=True,
    ).get(pk=ticket.department_id)
    if assignment_method == Department.ASSIGNMENT_METHOD_ROUND_ROBIN:
        with transaction.atomic():
            rotation = _get_locked_rotation(
                ticket.department_id,
                ticket.campus_id,
            )
            pool = list(pool_profiles(ticket))
            if not pool:
                model.objects.filter(
                    pk=ticket.pk,
                    assigned_to__isnull=True,
                ).update(routing_reason=NO_RESOLVER_REASON)
                ticket.routing_reason = NO_RESOLVER_REASON
                return None

            eligible, loads, skipped = eligible_officers(pool)
            if not eligible:
                _leave_unassigned(kind, ticket, pool)
                return None

            selected = pick_next_officer(
                eligible,
                rotation.last_resolver_id,
                loads,
            )
            officer = selected.user
            reason = _round_robin_reason(
                ticket,
                loads[selected.user_id],
                len(eligible),
                skipped,
            )
            if not _tag_ticket(
                kind,
                ticket,
                model,
                officer,
                reason,
                pool,
                timezone.now(),
            ):
                return None

            rotation.last_resolver = officer
            rotation.save(update_fields=["last_resolver", "updated_at"])
            return officer

    if assignment_method != Department.ASSIGNMENT_METHOD_LEAST_LOADED:
        raise ValueError(f"Unknown department assignment method: {assignment_method}")

    picked = pick_officer(ticket, pool)
    if picked is None:
        _leave_unassigned(kind, ticket, pool)
        return None

    officer, load, eligible, skipped = picked
    reason = _reason(ticket, load, eligible, skipped)

    with transaction.atomic():
        if not _tag_ticket(
            kind,
            ticket,
            model,
            officer,
            reason,
            pool,
            timezone.now(),
        ):
            return None

    return officer


def auto_assign(kind, ticket):
    """Tag an eligible officer using the department's configured method.

    Returns the officer, or None when the ticket stays unassigned. Never
    raises: a failure here must not stop a ticket from being created, so it
    is logged and the ticket is left as it was.
    """
    try:
        return _auto_assign(kind, ticket)
    except Exception:
        logger.exception(
            "Auto-assignment failed for %s ticket %s", kind, ticket.pk
        )
        return None