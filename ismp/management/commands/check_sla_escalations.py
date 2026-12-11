import logging
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from ismp.accounts import create_sla_escalation_notification
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_SUPERVISOR,
)
from ismp.escalation_email import send_escalation_email
from ismp.service_escalations import check_service_escalations
from ismp.models import (
    Incident,
    IncidentSlaEscalation,
    SuggestedResolver,
    UserProfile,
)
from ismp.sla_thresholds import (
    at_risk_window,
    at_risk_windows,
    elapsed_since,
    elapsed_waits,
    escalation_waits,
    remaining_time,
)

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = {"RESOLVED", "CLOSED"}


def escalation_recipients(incident):
    """Users who must be told about an SLA escalation for ``incident``.

    The union of the Department Supervisors of the incident's campus and
    department, its assigned resolver, and the officers it is suggested
    for. Inactive accounts are dropped and a user reached through more than
    one of those routes is returned once.
    """

    user_ids = set(
        UserProfile.objects.filter(
            role=ROLE_SUPERVISOR,
            campus_id=incident.campus_id,
            department_id=incident.department_id,
        ).values_list("user_id", flat=True)
    )
    if incident.assigned_to_id:
        user_ids.add(incident.assigned_to_id)
    user_ids.update(
        SuggestedResolver.objects.filter(incident=incident).values_list(
            "resolver_id", flat=True
        )
    )
    if not user_ids:
        return []

    return list(
        get_user_model()
        .objects.filter(pk__in=user_ids, is_active=True)
        .order_by("pk")
    )


def tier_recipients(event):
    """Return active recipients for the event's management tier."""

    incident = event.incident
    if event.event_type == IncidentSlaEscalation.EVENT_TIER3_ELAPSED:
        # Matrix Tier 3: the department's heads. Administrators are kept on
        # the list so they still see everything they saw before.
        user_ids = UserProfile.objects.filter(
            Q(role=ROLE_ADMINISTRATOR)
            | Q(
                role=ROLE_DEPARTMENT_HEAD,
                department_id=incident.department_id,
            )
        ).values_list("user_id", flat=True)
        return list(
            get_user_model()
            .objects.filter(pk__in=user_ids, is_active=True)
            .order_by("pk")
        )
    if event.event_type == IncidentSlaEscalation.EVENT_TIER3_OVERDUE:
        profile_filter = {"role": ROLE_ADMINISTRATOR}
    elif event.event_type in {
        IncidentSlaEscalation.EVENT_TIER2_OVERDUE,
        IncidentSlaEscalation.EVENT_TIER2_ELAPSED,
        IncidentSlaEscalation.EVENT_UNPICKED,
    }:
        profile_filter = {
            "role": ROLE_SUPERVISOR,
            "campus_id": incident.campus_id,
            "department_id": incident.department_id,
        }
    else:
        return escalation_recipients(incident)

    user_ids = UserProfile.objects.filter(**profile_filter).values_list(
        "user_id", flat=True
    )
    return list(
        get_user_model()
        .objects.filter(pk__in=user_ids, is_active=True)
        .order_by("pk")
    )


def escalation_event_is_current(
    event, incident, now, windows, waits, elapsed=None
):
    """Recheck event eligibility while holding the Incident row lock."""

    if (
        incident.deleted_at is not None
        or incident.status in TERMINAL_STATUSES
        or event.episode != incident.sla_escalation_episode
    ):
        return False

    tier2_minutes, tier3_minutes, unpicked_minutes = waits.get(
        (incident.category_id, incident.priority),
        (None, None, None),
    )
    if event.event_type == IncidentSlaEscalation.EVENT_UNPICKED:
        return (
            incident.unpicked_since is not None
            and event.unpicked_episode == incident.unpicked_episode
            and (
                incident.assigned_to_id is None
                or incident.accepted_at is None
            )
            and unpicked_minutes is not None
            and now
            >= incident.unpicked_since
            + timedelta(minutes=unpicked_minutes)
        )

    if event.event_type in {
        IncidentSlaEscalation.EVENT_TIER2_ELAPSED,
        IncidentSlaEscalation.EVENT_TIER3_ELAPSED,
    }:
        tier2_elapsed, tier3_elapsed = (elapsed or {}).get(
            (incident.category_id, incident.priority),
            (None, None),
        )
        minutes = (
            tier2_elapsed
            if event.event_type == IncidentSlaEscalation.EVENT_TIER2_ELAPSED
            else tier3_elapsed
        )
        return (
            incident.sla_paused_at is None
            and minutes is not None
            and now >= elapsed_since(incident) + timedelta(minutes=minutes)
        )

    if incident.sla_due_at is None:
        return False
    if event.event_type == IncidentSlaEscalation.EVENT_AT_RISK:
        remaining = remaining_time(incident, now)
        return (
            remaining is not None
            and remaining > timedelta(0)
            and remaining <= at_risk_window(incident, windows)
        )
    if event.event_type == IncidentSlaEscalation.EVENT_BREACHED:
        return (
            incident.sla_breach_at is not None
            and incident.sla_due_at <= now
            and event.created_at == incident.sla_breach_at
        )

    if incident.sla_breach_at is None:
        return False
    if event.event_type == IncidentSlaEscalation.EVENT_TIER2_OVERDUE:
        return (
            tier2_minutes is not None
            and event.created_at
            >= incident.sla_breach_at + timedelta(minutes=tier2_minutes)
            and now
            >= incident.sla_breach_at + timedelta(minutes=tier2_minutes)
        )
    if event.event_type == IncidentSlaEscalation.EVENT_TIER3_OVERDUE:
        tier2_event = (
            IncidentSlaEscalation.objects.filter(
                incident=incident,
                event_type=IncidentSlaEscalation.EVENT_TIER2_OVERDUE,
                created_at__gte=incident.sla_breach_at,
            )
            .order_by("created_at", "pk")
            .first()
        )
        return (
            tier2_event is not None
            and tier3_minutes is not None
            and event.created_at
            >= tier2_event.created_at + timedelta(minutes=tier3_minutes)
            and now
            >= tier2_event.created_at + timedelta(minutes=tier3_minutes)
        )
    return False


class Command(BaseCommand):
    help = (
        "Create DS-04 and tiered SLA escalation events for Incidents."
    )

    def handle(self, *args, **options):
        self.handle_incidents()
        # Service requests run after incidents and can never stop them.
        try:
            counts = check_service_escalations()
            self.stdout.write(
                "Service escalation check complete: "
                + ", ".join(f"{key}={value}" for key, value in counts.items())
            )
        except Exception:
            logger.exception("Service escalation check failed; will retry.")
            self.stderr.write(
                self.style.ERROR("Service escalation check failed; will retry.")
            )

    def handle_incidents(self):
        now = timezone.now()
        windows = at_risk_windows()
        waits = escalation_waits()
        elapsed = elapsed_waits()

        active_statuses = {
            value
            for value, _ in Incident.STATUS_CHOICES
            if value not in TERMINAL_STATUSES
        }
        events_created = {
            IncidentSlaEscalation.EVENT_AT_RISK: 0,
            IncidentSlaEscalation.EVENT_BREACHED: 0,
            IncidentSlaEscalation.EVENT_TIER2_OVERDUE: 0,
            IncidentSlaEscalation.EVENT_TIER3_OVERDUE: 0,
            IncidentSlaEscalation.EVENT_UNPICKED: 0,
            IncidentSlaEscalation.EVENT_TIER2_ELAPSED: 0,
            IncidentSlaEscalation.EVENT_TIER3_ELAPSED: 0,
        }
        incident_ids = list(
            Incident.objects.filter(
                deleted_at__isnull=True,
                status__in=active_statuses,
                sla_paused_at__isnull=True,
            )
            .filter(
                Q(sla_due_at__isnull=False)
                | Q(unpicked_since__isnull=False)
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        notifications_created = 0
        notifications_attempted = 0
        errors = 0

        for incident_id in incident_ids:
            try:
                with transaction.atomic():
                    incident = (
                        Incident.objects.select_for_update()
                        .filter(
                            pk=incident_id,
                            deleted_at__isnull=True,
                            status__in=active_statuses,
                            sla_paused_at__isnull=True,
                        )
                        .first()
                    )
                    if incident is None:
                        continue

                    tier2_minutes, tier3_minutes, unpicked_minutes = waits.get(
                        (incident.category_id, incident.priority),
                        (None, None, None),
                    )
                    tier2_elapsed, tier3_elapsed = elapsed.get(
                        (incident.category_id, incident.priority),
                        (None, None),
                    )
                    uses_elapsed = (
                        tier2_elapsed is not None or tier3_elapsed is not None
                    )
                    if uses_elapsed:
                        # The client matrix times replace the older
                        # "after the breach" tiers for this target.
                        tier2_minutes = None
                        tier3_minutes = None

                    remaining = remaining_time(incident, now)
                    if remaining is not None:
                        if remaining <= timedelta(0):
                            if incident.sla_breach_at is None:
                                breach_event, created = (
                                    IncidentSlaEscalation.objects.get_or_create(
                                        incident=incident,
                                        episode=(
                                            incident.sla_escalation_episode
                                        ),
                                        event_type=(
                                            IncidentSlaEscalation.EVENT_BREACHED
                                        ),
                                        tier=1,
                                        unpicked_episode=1,
                                    )
                                )
                                incident.sla_breach_at = breach_event.created_at
                                incident.save(update_fields=["sla_breach_at"])
                                if created:
                                    events_created[
                                        IncidentSlaEscalation.EVENT_BREACHED
                                    ] += 1
                            event_type = None
                        elif remaining <= at_risk_window(incident, windows):
                            event_type = IncidentSlaEscalation.EVENT_AT_RISK
                        else:
                            event_type = None

                        if event_type is not None and event_type != (
                            IncidentSlaEscalation.EVENT_BREACHED
                        ):
                            _, created = (
                                IncidentSlaEscalation.objects.get_or_create(
                                    incident=incident,
                                    episode=incident.sla_escalation_episode,
                                    event_type=event_type,
                                    tier=0,
                                    unpicked_episode=1,
                                )
                            )
                            if created:
                                events_created[event_type] += 1

                    breach_at = incident.sla_breach_at
                    tier2_event = None
                    if (
                        breach_at is not None
                        and tier2_minutes is not None
                        and now
                        >= breach_at + timedelta(minutes=tier2_minutes)
                    ):
                        tier2_event = (
                            IncidentSlaEscalation.objects.filter(
                                incident=incident,
                                event_type=IncidentSlaEscalation.EVENT_TIER2_OVERDUE,
                                created_at__gte=breach_at,
                            )
                            .order_by("created_at", "pk")
                            .first()
                        )
                        if (
                            tier2_event is None
                            or (
                                tier2_event.episode
                                != incident.sla_escalation_episode
                                and tier2_event.notifications_sent_at is None
                                and tier2_event.acknowledged_at is None
                            )
                        ):
                            tier2_event, created = (
                                IncidentSlaEscalation.objects.get_or_create(
                                    incident=incident,
                                    episode=incident.sla_escalation_episode,
                                    event_type=(
                                        IncidentSlaEscalation.EVENT_TIER2_OVERDUE
                                    ),
                                    tier=2,
                                    unpicked_episode=1,
                                )
                            )
                            if created:
                                events_created[
                                    IncidentSlaEscalation.EVENT_TIER2_OVERDUE
                                ] += 1

                    if (
                        tier2_event is not None
                        and tier3_minutes is not None
                        and now
                        >= tier2_event.created_at
                        + timedelta(minutes=tier3_minutes)
                    ):
                        tier3_event = (
                            IncidentSlaEscalation.objects.filter(
                                incident=incident,
                                event_type=(
                                    IncidentSlaEscalation.EVENT_TIER3_OVERDUE
                                ),
                                created_at__gte=breach_at,
                            )
                            .order_by("created_at", "pk")
                            .first()
                        )
                        if (
                            tier3_event is None
                            or (
                                tier3_event.episode
                                != incident.sla_escalation_episode
                                and tier3_event.notifications_sent_at is None
                                and tier3_event.acknowledged_at is None
                            )
                        ):
                            _, created = (
                                IncidentSlaEscalation.objects.get_or_create(
                                    incident=incident,
                                    episode=incident.sla_escalation_episode,
                                    event_type=(
                                        IncidentSlaEscalation.EVENT_TIER3_OVERDUE
                                    ),
                                    tier=3,
                                    unpicked_episode=1,
                                )
                            )
                            if created:
                                events_created[
                                    IncidentSlaEscalation.EVENT_TIER3_OVERDUE
                                ] += 1

                    is_unpicked = (
                        incident.assigned_to_id is None
                        or incident.accepted_at is None
                    )
                    if (
                        incident.unpicked_since is not None
                        and is_unpicked
                        and unpicked_minutes is not None
                        and now
                        >= incident.unpicked_since
                        + timedelta(minutes=unpicked_minutes)
                    ):
                        _, created = (
                            IncidentSlaEscalation.objects.get_or_create(
                                incident=incident,
                                episode=incident.sla_escalation_episode,
                                event_type=IncidentSlaEscalation.EVENT_UNPICKED,
                                tier=2,
                                unpicked_episode=incident.unpicked_episode,
                            )
                        )
                        if created:
                            events_created[
                                IncidentSlaEscalation.EVENT_UNPICKED
                            ] += 1

                    if uses_elapsed:
                        started = elapsed_since(incident)
                        for event_type, minutes, tier in (
                            (
                                IncidentSlaEscalation.EVENT_TIER2_ELAPSED,
                                tier2_elapsed,
                                2,
                            ),
                            (
                                IncidentSlaEscalation.EVENT_TIER3_ELAPSED,
                                tier3_elapsed,
                                3,
                            ),
                        ):
                            if minutes is None or now < started + timedelta(
                                minutes=minutes
                            ):
                                continue
                            _, created = (
                                IncidentSlaEscalation.objects.get_or_create(
                                    incident=incident,
                                    episode=incident.sla_escalation_episode,
                                    event_type=event_type,
                                    tier=tier,
                                    unpicked_episode=1,
                                )
                            )
                            if created:
                                events_created[event_type] += 1
            except Exception:
                errors += 1
                logger.exception(
                    "Could not record SLA escalation for incident %s",
                    incident_id,
                )
                self.stderr.write(
                    self.style.ERROR(
                        f"Could not record escalation for incident {incident_id}."
                    )
                )

        pending_event_ids = list(
            IncidentSlaEscalation.objects.filter(
                notifications_sent_at__isnull=True,
                acknowledged_at__isnull=True,
                incident__deleted_at__isnull=True,
                incident__status__in=active_statuses,
                episode=F("incident__sla_escalation_episode"),
            )
            .filter(
                ~Q(event_type=IncidentSlaEscalation.EVENT_UNPICKED)
                | Q(
                    event_type=IncidentSlaEscalation.EVENT_UNPICKED,
                    unpicked_episode=F("incident__unpicked_episode"),
                    incident__unpicked_since__isnull=False,
                )
                & (
                    Q(incident__assigned_to__isnull=True)
                    | Q(incident__accepted_at__isnull=True)
                )
            )
            .order_by("pk")
            .values_list("pk", "incident_id")
        )
        for event_id, incident_id in pending_event_ids:
            event_notifications_attempted = 0
            event_notifications_created = 0
            try:
                with transaction.atomic():
                    incident = (
                        Incident.objects.select_for_update()
                        .filter(
                            pk=incident_id,
                            deleted_at__isnull=True,
                            status__in=active_statuses,
                        )
                        .first()
                    )
                    if incident is None:
                        continue
                    event = (
                        IncidentSlaEscalation.objects.select_for_update(
                            of=("self",)
                        )
                        .filter(
                            pk=event_id,
                            notifications_sent_at__isnull=True,
                            acknowledged_at__isnull=True,
                        )
                        .first()
                    )
                    if (
                        event is None
                        or event.incident_id != incident.pk
                        or not escalation_event_is_current(
                            event, incident, now, windows, waits, elapsed
                        )
                    ):
                        continue

                    event.incident = incident
                    recipients = tier_recipients(event)
                    if not recipients:
                        errors += 1
                        logger.warning(
                            "No active escalation recipient for incident %s "
                            "(campus=%s, department=%s); escalation %s remains "
                            "pending notification.",
                            event.incident.ticket_number,
                            event.incident.campus_id,
                            event.incident.department_id,
                            event.pk,
                        )
                        continue

                    for recipient in recipients:
                        event_notifications_attempted += 1
                        _, created = create_sla_escalation_notification(
                            recipient,
                            event,
                        )
                        if created:
                            event_notifications_created += 1

                    IncidentSlaEscalation.objects.filter(
                        pk=event.pk,
                        notifications_sent_at__isnull=True,
                    ).update(notifications_sent_at=now)
                notifications_attempted += event_notifications_attempted
                notifications_created += event_notifications_created
                for recipient in recipients:
                    send_escalation_email(recipient, event)
            except Exception:
                notifications_attempted += event_notifications_attempted
                errors += 1
                logger.exception(
                    "Could not notify recipients for SLA escalation %s",
                    event_id,
                )
                self.stderr.write(
                    self.style.ERROR(
                        f"Could not notify recipients for escalation "
                        f"{event_id}; a later check will retry."
                    )
                )

        self.stdout.write(
            "SLA escalation check complete: "
            f"incidents_examined={len(incident_ids)}, "
            f"at_risk_events_created="
            f"{events_created[IncidentSlaEscalation.EVENT_AT_RISK]}, "
            f"breached_events_created="
            f"{events_created[IncidentSlaEscalation.EVENT_BREACHED]}, "
            f"tier2_events_created="
            f"{events_created[IncidentSlaEscalation.EVENT_TIER2_OVERDUE]}, "
            f"tier3_events_created="
            f"{events_created[IncidentSlaEscalation.EVENT_TIER3_OVERDUE]}, "
            f"unpicked_events_created="
            f"{events_created[IncidentSlaEscalation.EVENT_UNPICKED]}, "
            f"notifications_attempted={notifications_attempted}, "
            f"notifications_created={notifications_created}, "
            f"errors={errors}"
        )
        self.stdout.write(
            "Matrix escalation events created: "
            f"tier2_elapsed="
            f"{events_created[IncidentSlaEscalation.EVENT_TIER2_ELAPSED]}, "
            f"tier3_elapsed="
            f"{events_created[IncidentSlaEscalation.EVENT_TIER3_ELAPSED]}"
        )