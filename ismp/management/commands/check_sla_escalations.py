import logging
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from ismp.accounts import create_sla_escalation_notification
from ismp.campus_queue import ROLE_SUPERVISOR
from ismp.models import Incident, IncidentSlaEscalation, UserProfile

logger = logging.getLogger(__name__)

AT_RISK_WINDOW = timedelta(minutes=60)
TERMINAL_STATUSES = {"RESOLVED", "CLOSED"}


class Command(BaseCommand):
    help = (
        "Create at-risk and breached SLA events for Incidents and notify "
        "their Department Supervisors."
    )

    def handle(self, *args, **options):
        now = timezone.now()
        active_statuses = {
            value
            for value, _ in Incident.STATUS_CHOICES
            if value not in TERMINAL_STATUSES
        }
        incident_ids = list(
            Incident.objects.filter(
                deleted_at__isnull=True,
                sla_due_at__isnull=False,
                status__in=active_statuses,
                sla_paused_at__isnull=True,
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        events_created = {
            IncidentSlaEscalation.EVENT_AT_RISK: 0,
            IncidentSlaEscalation.EVENT_BREACHED: 0,
        }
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
                            sla_due_at__isnull=False,
                            status__in=active_statuses,
                            sla_paused_at__isnull=True,
                        )
                        .first()
                    )
                    if incident is None:
                        continue

                    remaining = incident.sla_due_at - now
                    if remaining <= timedelta(0):
                        event_type = IncidentSlaEscalation.EVENT_BREACHED
                    elif remaining <= AT_RISK_WINDOW:
                        event_type = IncidentSlaEscalation.EVENT_AT_RISK
                    else:
                        continue

                    _, created = IncidentSlaEscalation.objects.get_or_create(
                        incident=incident,
                        episode=incident.sla_escalation_episode,
                        event_type=event_type,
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
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        for event_id in pending_event_ids:
            event_notifications_attempted = 0
            event_notifications_created = 0
            try:
                with transaction.atomic():
                    event = (
                        IncidentSlaEscalation.objects.select_for_update(
                            of=("self",)
                        )
                        .select_related("incident")
                        .filter(
                            pk=event_id,
                            notifications_sent_at__isnull=True,
                            acknowledged_at__isnull=True,
                            incident__deleted_at__isnull=True,
                            incident__status__in=active_statuses,
                            episode=F("incident__sla_escalation_episode"),
                        )
                        .first()
                    )
                    if event is None:
                        continue

                    supervisors = list(
                        UserProfile.objects.filter(
                            role=ROLE_SUPERVISOR,
                            campus_id=event.incident.campus_id,
                            department_id=event.incident.department_id,
                            user__is_active=True,
                        ).select_related("user")
                    )
                    if not supervisors:
                        errors += 1
                        logger.warning(
                            "No active Department Supervisor for incident %s "
                            "(campus=%s, department=%s); escalation %s remains "
                            "pending notification.",
                            event.incident.ticket_number,
                            event.incident.campus_id,
                            event.incident.department_id,
                            event.pk,
                        )
                        continue

                    for profile in supervisors:
                        event_notifications_attempted += 1
                        _, created = create_sla_escalation_notification(
                            profile.user,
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
            except Exception:
                notifications_attempted += event_notifications_attempted
                errors += 1
                logger.exception(
                    "Could not notify supervisors for SLA escalation %s",
                    event_id,
                )
                self.stderr.write(
                    self.style.ERROR(
                        f"Could not notify supervisors for escalation "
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
            f"notifications_attempted={notifications_attempted}, "
            f"notifications_created={notifications_created}, "
            f"errors={errors}"
        )
