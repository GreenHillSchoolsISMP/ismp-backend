"""Status-update emails for public reporters.

When a public report moves to In Progress, On Hold, Resolved or Closed, the
reporter (if they gave an email and consented) gets a short update. The mail
never contains the reporter's name, the report text,
internal notes or staff details. The only staff-written text is the hold
reason, which staff already write for the requester to read.

The email has a plain-text part and a styled HTML part that matches the
"We received your report" email. Both carry the same details.

Nothing here can fail a status change: errors are logged without the address
and swallowed. Each status change is emailed at most once, because its audit
entry is claimed in StatusEmailLog before sending.
"""

import logging
import threading

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import IntegrityError, connections, transaction
from django.template.loader import render_to_string

from ismp.models import Incident, StatusEmailLog, TicketAuditEntry
from ismp.report_email import _attach_logo, tracking_link
from ismp.ticket_feedback import feedback_link

logger = logging.getLogger(__name__)

HOLD_WITH_REASON = "PENDING_PARTS"

HTML_TEMPLATE = "ismp/emails/status_update.html"

# status -> (label used in the subject, sentence at the top of the email)
MESSAGES = {
    "IN_PROGRESS": (
        "In progress",
        "Your report is now being worked on by the service team.",
    ),
    "PENDING": (
        "On hold",
        ("Your report is on hold while we wait for further action or "
         "information."),
    ),
    "PENDING_PARTS": (
        "On hold",
        "Your report is on hold while parts are being sourced.",
    ),
    "RESOLVED": ("Resolved", "Your report has been resolved kindly confirm your satisfaction."),
    "REOPENED": (
        "Reopened",
        "Your report has been reopened and sent to the Head of the service team.",
    ),
    "CLOSED": ("Closed", "Your report has been closed."),
}

# status -> how the styled email looks and what it tells the reader.
# accent: card edge and status line; pill_*: the status badge.
STYLES = {
    "IN_PROGRESS": {
        "heading": "Your report is being worked on",
        "accent": "#2c5be0",
        "pill_bg": "#e4ebff",
        "pill_color": "#1d3fa8",
        "note": (
            "A member of the team has picked it up. We will email you "
            "again when its status changes."
        ),
    },
    "PENDING": {
        "heading": "Your report is on hold",
        "accent": "#b26a00",
        "pill_bg": "#fff1d6",
        "pill_color": "#8a5200",
        "note": (
            "Work will carry on once the hold is lifted. You do not need "
            "to do anything, and we will email you when it moves again."
        ),
    },
    "PENDING_PARTS": {
        "heading": "Your report is on hold",
        "accent": "#b26a00",
        "pill_bg": "#fff1d6",
        "pill_color": "#8a5200",
        "note": (
            "Work will carry on once the parts arrive. You do not need "
            "to do anything, and we will email you when it moves again."
        ),
    },
    "RESOLVED": {
        "heading": "Your report has been resolved",
        "accent": "#17803d",
        "pill_bg": "#dcf4e4",
        "pill_color": "#0f6030",
        "note": (
            "Please check that the problem is fixed. You can open the "
            "tracker at any time to see where your report stands."
        ),
    },
    "REOPENED": {
        "heading": "Your report has been reopened",
        "accent": "#b26a00",
        "pill_bg": "#fff1d6",
        "pill_color": "#8a5200",
        "note": (
            "Thank you for telling us the problem is not fixed. Head of the service team "
            " has been told and will assign someone. We will email you "
            "again when it is picked up."
        ),
    },
    "CLOSED": {
        "heading": "Your report has been closed",
        "accent": "#4a5570",
        "pill_bg": "#e9ecf3",
        "pill_color": "#3a4460",
        "note": (
            "This report is now closed. You can still open the tracker "
            "with your ticket number to see its history."
        ),
    },
}

SUBJECT = "Update on your report {ticket_number}: {label}"

BODY = """\
Hello,

{sentence}
{reason_block}
Ticket number: {ticket_number}
Status: {label}

{action}
{link}

You are receiving this because this address was given when the report was
made. If that was not you, you can ignore this email.

GreenHill ISMP
"""


def _label(status):
    return MESSAGES[status][0] if status in MESSAGES else None


def _wants_email(incident, new_status):
    """True if this incident's reporter should be told about `new_status`."""
    return bool(
        settings.ISMP_STATUS_EMAILS
        and new_status in MESSAGES
        and incident.source == "public"
        and not incident.is_anonymous
        and incident.consent_given
        and (incident.reporter_email or "").strip()
    )


def notify_status_change(kind, ticket, entry):
    """Called after a status change is recorded. Never raises.

    Sends only after the surrounding database transaction commits, so a
    change that is rolled back is never announced.
    """
    try:
        if kind != "incident":
            return
        old_status, new_status = entry.old_value, entry.new_value
        if not _wants_email(ticket, new_status):
            return
        # Moving between two kinds of hold, or to the same status, is not
        # news for the reporter.
        if _label(old_status) == _label(new_status):
            return
        transaction.on_commit(lambda: _dispatch(ticket.pk, entry.pk))
    except Exception as error:  # noqa: BLE001 - never break a status change
        logger.warning(
            "Status email was not queued (%s).", type(error).__name__
        )


def _dispatch(incident_id, entry_id):
    """Send in the background so staff never wait for the mail server."""

    def run():
        try:
            deliver(incident_id, entry_id)
        finally:
            connections.close_all()

    threading.Thread(target=run, daemon=True).start()


def deliver(incident_id, entry_id):
    """Claim the status change, then send. Returns True if mail was sent."""
    try:
        incident = Incident.objects.get(pk=incident_id)
        entry = TicketAuditEntry.objects.get(pk=entry_id)
        if not _wants_email(incident, entry.new_value):
            return False

        try:
            with transaction.atomic():
                log = StatusEmailLog.objects.create(
                    audit_entry=entry,
                    incident=incident,
                    status=entry.new_value,
                )
        except IntegrityError:
            return False  # this change was already handled

        sent = _send(incident, entry)
        if sent:
            StatusEmailLog.objects.filter(pk=log.pk).update(sent=True)
        return sent
    except Exception as error:  # noqa: BLE001 - never break a status change
        logger.warning(
            "Status email for entry %s was not sent (%s).",
            entry_id,
            type(error).__name__,
        )
        return False


def _send(incident, entry):
    label, sentence = MESSAGES[entry.new_value]
    reason = ""
    if entry.new_value == HOLD_WITH_REASON and entry.reason.strip():
        reason = entry.reason.strip()
    reason_block = f"\nReason: {reason}\n" if reason else ""

    try:
        ticket_number = incident.ticket_number
        if entry.new_value == "RESOLVED":
            # The button asks the reporter to confirm and rate the resolution.
            link = feedback_link(ticket_number)
            cta_label = "Confirm your resolution"
            action = (
                "To confirm your resolution and tell us how it was handled, "
                "open this link:"
            )
        else:
            link = tracking_link(ticket_number)
            cta_label = "Track your report"
            action = (
                "To follow your report, open this link or enter your ticket "
                "number on the\ntracking page:"
            )
        message = EmailMultiAlternatives(
            subject=SUBJECT.format(ticket_number=ticket_number, label=label),
            body=BODY.format(
                sentence=sentence,
                reason_block=reason_block,
                ticket_number=ticket_number,
                label=label,
                link=link,
                action=action,
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[incident.reporter_email.strip()],
        )
        # The styled version. Django escapes every value, and the context
        # holds only what the plain text carries.
        style = STYLES[entry.new_value]
        message.attach_alternative(
            render_to_string(
                HTML_TEMPLATE,
                {
                    "ticket_number": ticket_number,
                    "track_url": link,
                    "label": label,
                    "sentence": sentence,
                    "reason": reason,
                    "cta_label": cta_label,
                    **style,
                },
            ),
            "text/html",
        )
        _attach_logo(message)
        sent = message.send(fail_silently=False)
    except Exception as error:  # noqa: BLE001 - mail errors can hold the address
        logger.warning(
            "Status email for %s was not sent (%s).",
            incident.ticket_number,
            type(error).__name__,
        )
        return False
    return sent == 1