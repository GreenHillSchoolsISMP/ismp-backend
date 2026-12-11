"""Escalation of service requests that nobody picks up in time.

Service requests escalate one way only. When a request has no assignee, or
an assignee who has not accepted it, for SERVICE_UNPICKED_WAIT_MINUTES
(24 hours by default), the supervisors of its campus and department are
told. The wait is clock time; if it ends outside working hours the
escalation waits for the next working-hours start. One escalation per
unpicked spell: if the request is unassigned again later, it can escalate
again.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from ismp.campus_queue import ROLE_SUPERVISOR
from ismp.escalation_email import queue_link
from ismp.models import (
    Notification,
    ServiceRequest,
    ServiceRequestEscalation,
    UserProfile,
)
from ismp.sla_calendar import is_working_time, next_working_start
from ismp.sla_config import load_calendar

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = ("RESOLVED", "CLOSED")
DEFAULT_WAIT_MINUTES = 1440

EMAIL_SUBJECT = "Service request not picked up: {ticket_number}"
EMAIL_BODY = """\
Hello,

Service request {ticket_number} has not been picked up within {hours} hours.

Title: {title}
Department: {department}
Campus: {campus}
Status: {status}
Raised: {raised}

Open the escalation queue to act on it:
{link}

You are receiving this because you supervise this department on this campus.

GreenHill ISMP
"""


def wait():
    minutes = getattr(
        settings, "SERVICE_UNPICKED_WAIT_MINUTES", DEFAULT_WAIT_MINUTES
    )
    return timedelta(minutes=minutes)


def wait_hours():
    return round(wait().total_seconds() / 3600)


def escalation_due_at(unpicked_since, calendar):
    """When an unpicked spell escalates: after the wait, in working hours."""

    due = unpicked_since + wait()
    try:
        if not is_working_time(due, calendar):
            due = next_working_start(due, calendar)
    except ValueError:
        # No working time configured at all: fall back to clock time.
        pass
    return due


def open_unpicked():
    """Live service requests with no assignee, or one who has not accepted."""

    return (
        ServiceRequest.objects.filter(
            ticket_type="SERVICE",
            deleted_at__isnull=True,
            unpicked_since__isnull=False,
        )
        .exclude(status__in=TERMINAL_STATUSES)
        .filter(Q(assigned_to__isnull=True) | Q(accepted_at__isnull=True))
    )


def recipients(service_request):
    """Active supervisors of the request's campus and department."""

    if service_request.campus_id is None or service_request.department_id is None:
        return []
    user_ids = UserProfile.objects.filter(
        role=ROLE_SUPERVISOR,
        campus_id=service_request.campus_id,
        department_id=service_request.department_id,
    ).values_list("user_id", flat=True)
    return list(
        get_user_model()
        .objects.filter(pk__in=user_ids, is_active=True)
        .order_by("pk")
    )


def create_notification(user, escalation):
    request = escalation.service_request
    return Notification.objects.get_or_create(
        service_escalation=escalation,
        user=user,
        defaults={
            "kind": "ticket",
            "title": f"Service request {request.ticketNumber} not picked up",
            "message": (
                f'"{request.title}" ({request.ticketNumber}) has not been '
                f"picked up within {wait_hours()} hours."
            ),
            "ticket_number": request.ticketNumber,
        },
    )


def send_email(user, escalation):
    """Email one supervisor about one escalation. Never raises."""

    try:
        if not getattr(settings, "ISMP_ESCALATION_EMAILS", False):
            return False
        address = (user.email or "").strip()
        if not user.is_active or not address:
            return False
        request = escalation.service_request
        message = EmailMultiAlternatives(
            subject=EMAIL_SUBJECT.format(ticket_number=request.ticketNumber),
            body=EMAIL_BODY.format(
                ticket_number=request.ticketNumber,
                hours=wait_hours(),
                title=request.title,
                department=getattr(request.department, "name", ""),
                campus=getattr(request.campus, "name", ""),
                status=request.get_status_display(),
                raised=timezone.localtime(request.createdAt).strftime(
                    "%d %b %Y, %H:%M"
                ),
                link=queue_link(),
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[address],
        )
        return message.send(fail_silently=False) == 1
    except Exception as error:  # noqa: BLE001 - never break an escalation
        logger.warning(
            "Service escalation email for event %s was not sent (%s).",
            getattr(escalation, "pk", None),
            type(error).__name__,
        )
        return False


def check_service_escalations(now=None):
    """Record due escalations, then notify their supervisors."""

    now = now or timezone.now()
    calendar = load_calendar()
    counts = {"examined": 0, "created": 0, "notified": 0, "errors": 0}

    request_ids = list(
        open_unpicked().order_by("pk").values_list("pk", flat=True)
    )
    counts["examined"] = len(request_ids)
    for request_id in request_ids:
        try:
            with transaction.atomic():
                request = (
                    open_unpicked()
                    .select_for_update()
                    .filter(pk=request_id)
                    .first()
                )
                if request is None:
                    continue
                if now < escalation_due_at(request.unpicked_since, calendar):
                    continue
                _, created = ServiceRequestEscalation.objects.get_or_create(
                    service_request=request,
                    unpicked_episode=request.unpicked_episode,
                )
                if created:
                    counts["created"] += 1
        except Exception:
            counts["errors"] += 1
            logger.exception(
                "Could not record escalation for service request %s",
                request_id,
            )

    pending_ids = list(
        ServiceRequestEscalation.objects.filter(
            notifications_sent_at__isnull=True,
            acknowledged_at__isnull=True,
            unpicked_episode=F("service_request__unpicked_episode"),
            service_request__in=open_unpicked(),
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    for escalation_id in pending_ids:
        try:
            with transaction.atomic():
                escalation = (
                    ServiceRequestEscalation.objects.select_for_update(
                        of=("self",)
                    )
                    .select_related(
                        "service_request",
                        "service_request__campus",
                        "service_request__department",
                    )
                    .filter(pk=escalation_id, notifications_sent_at__isnull=True)
                    .first()
                )
                if escalation is None:
                    continue
                users = recipients(escalation.service_request)
                if not users:
                    counts["errors"] += 1
                    logger.warning(
                        "No active supervisor for service request %s "
                        "(campus=%s, department=%s); escalation %s stays "
                        "pending.",
                        escalation.service_request.ticketNumber,
                        escalation.service_request.campus_id,
                        escalation.service_request.department_id,
                        escalation.pk,
                    )
                    continue
                for user in users:
                    create_notification(user, escalation)
                ServiceRequestEscalation.objects.filter(pk=escalation.pk).update(
                    notifications_sent_at=now
                )
            for user in users:
                send_email(user, escalation)
            counts["notified"] += 1
        except Exception:
            counts["errors"] += 1
            logger.exception(
                "Could not notify supervisors for service escalation %s",
                escalation_id,
            )
    return counts
