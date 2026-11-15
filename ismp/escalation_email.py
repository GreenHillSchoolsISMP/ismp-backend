"""Escalation emails for staff.

Sent to the same people who get the in-app escalation alert. The look follows
the public confirmation email; only the content differs. It carries ticket
details staff are already allowed to see, never the report description.

Nothing here can fail an escalation: errors are logged (type only, never the
address) and swallowed. Each recipient is emailed at most once per
escalation, tracked in EscalationEmailLog. A failed send leaves its row
unsent, so it is retried while the escalation is still pending.
"""

import logging
import threading

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives
from django.db import connections
from django.template.loader import render_to_string
from django.utils import timezone

from ismp.models import EscalationEmailLog, IncidentSlaEscalation
from ismp.priority_labels import priority_display
from ismp.report_email import _attach_logo

logger = logging.getLogger(__name__)

HTML_TEMPLATE = "ismp/emails/escalation.html"
SUBJECT = "[{priority}] Escalated to Tier {tier}: {ticket_number}"

BODY = """\
Hello,

This ticket has been escalated to Tier {tier}.

{reason}

Ticket number: {ticket_number}
Title: {title}
Priority: {priority}
Department: {department}
Campus: {campus}
Status: {status}
SLA deadline: {deadline}

Open the escalation queue to act on it:
{link}

You are receiving this because your role receives Tier {tier} escalations
for this department.

GreenHill ISMP
"""

PRIORITY_COLORS = {"P1": "#c62828", "P2": "#e65100"}
DEFAULT_PRIORITY_COLOR = "#0b1f5c"


def queue_link():
    base = settings.ISMP_PUBLIC_URL.rstrip("/")
    path = "/" + settings.ISMP_STAFF_ESCALATIONS_PATH.lstrip("/")
    return base + path


def _person_name(user):
    if user is None:
        return "A team member"
    profile = getattr(user, "profile", None)
    return (
        (profile.full_name if profile is not None else "")
        or user.get_username()
    )


def _reason(escalation):
    event_type = escalation.event_type
    if event_type in {
        IncidentSlaEscalation.EVENT_MANUAL_TIER2,
        IncidentSlaEscalation.EVENT_MANUAL_TIER3,
    }:
        return (
            f"{_person_name(escalation.escalated_by)} escalated this ticket "
            f"and wrote: {escalation.reason}"
        )
    if event_type == IncidentSlaEscalation.EVENT_UNPICKED:
        return "Nobody has picked this ticket up yet."
    if event_type in {
        IncidentSlaEscalation.EVENT_TIER2_ELAPSED,
        IncidentSlaEscalation.EVENT_TIER3_ELAPSED,
    }:
        return "It is still unresolved and has passed its escalation point."
    return "It is past its SLA deadline."


def _context(escalation):
    incident = escalation.incident
    deadline = "Not set"
    if incident.sla_due_at is not None:
        deadline = timezone.localtime(incident.sla_due_at).strftime(
            "%d %b %Y, %H:%M"
        )
    return {
        "tier": escalation.tier,
        "reason": _reason(escalation),
        "ticket_number": incident.ticket_number,
        "title": incident.title,
        "priority": incident.priority,
        "priority_display": priority_display(incident.priority),
        "priority_color": PRIORITY_COLORS.get(
            incident.priority, DEFAULT_PRIORITY_COLOR
        ),
        "department": getattr(incident.department, "name", ""),
        "campus": getattr(incident.campus, "name", ""),
        "status": incident.get_status_display(),
        "deadline": deadline,
        "queue_url": queue_link(),
    }


def _send(address, escalation):
    context = _context(escalation)
    message = EmailMultiAlternatives(
        subject=SUBJECT.format(
            priority=context["priority_display"],
            tier=context["tier"],
            ticket_number=context["ticket_number"],
        ),
        body=BODY.format(
            tier=context["tier"],
            reason=context["reason"],
            ticket_number=context["ticket_number"],
            title=context["title"],
            priority=context["priority_display"],
            department=context["department"],
            campus=context["campus"],
            status=context["status"],
            deadline=context["deadline"],
            link=context["queue_url"],
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[address],
    )
    message.attach_alternative(
        render_to_string(HTML_TEMPLATE, context), "text/html"
    )
    _attach_logo(message)
    return message.send(fail_silently=False) == 1


def send_escalation_email(user, escalation):
    """Email one staff member about one escalation. Never raises.

    Returns True only when this call handed a new message to the mail server.
    """

    try:
        if not settings.ISMP_ESCALATION_EMAILS:
            return False
        address = (user.email or "").strip()
        if not user.is_active or not address:
            return False

        log, _ = EscalationEmailLog.objects.get_or_create(
            escalation=escalation, user=user
        )
        if log.sent:
            return False

        sent = _send(address, escalation)
        if sent:
            EscalationEmailLog.objects.filter(pk=log.pk).update(sent=True)
        return sent
    except Exception as error:  # noqa: BLE001 - never break an escalation
        logger.warning(
            "Escalation email for event %s was not sent (%s).",
            getattr(escalation, "pk", None),
            type(error).__name__,
        )
        return False


def send_in_background(escalation_id, user_ids):
    """Send in a thread so the person who escalated never waits on mail."""

    def run():
        try:
            escalation = IncidentSlaEscalation.objects.select_related(
                "incident",
                "incident__department",
                "incident__campus",
                "escalated_by",
            ).get(pk=escalation_id)
            for user in get_user_model().objects.filter(
                pk__in=user_ids, is_active=True
            ):
                send_escalation_email(user, escalation)
        except Exception as error:  # noqa: BLE001
            logger.warning(
                "Escalation emails for event %s were not sent (%s).",
                escalation_id,
                type(error).__name__,
            )
        finally:
            connections.close_all()

    threading.Thread(target=run, daemon=True).start()