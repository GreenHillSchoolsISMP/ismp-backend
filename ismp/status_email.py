"""Status-update emails for public reporters.

When a public report moves to In Progress, On Hold, Resolved or Closed, the
reporter (if they gave an email and consented) gets a short update. The mail
never contains the tracking code, the reporter's name, the report text,
internal notes or staff details. The only staff-written text is the hold
reason, which staff already write for the requester to read.

Nothing here can fail a status change: errors are logged without the address
and swallowed. Each status change is emailed at most once, because its audit
entry is claimed in StatusEmailLog before sending.
"""

import logging
import threading

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, connections, transaction

from ismp.models import Incident, StatusEmailLog, TicketAuditEntry
from ismp.report_email import tracking_link

logger = logging.getLogger(__name__)

HOLD_WITH_REASON = "PENDING_PARTS"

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
    "RESOLVED": ("Resolved", "Your report has been marked as resolved."),
    "CLOSED": ("Closed", "Your report has been closed."),
}

SUBJECT = "Update on your report {ticket_number}: {label}"

BODY = """\
Hello,

{sentence}
{reason_block}
Ticket number: {ticket_number}
Status: {label}

To follow your report, open this link and enter your tracking code:
{link}

Your tracking code was shown when you made the report and in our first
email. We do not repeat it here.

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
    reason_block = ""
    if entry.new_value == HOLD_WITH_REASON and entry.reason.strip():
        reason_block = f"\nReason: {entry.reason.strip()}\n"

    try:
        sent = send_mail(
            subject=SUBJECT.format(
                ticket_number=incident.ticket_number, label=label
            ),
            message=BODY.format(
                sentence=sentence,
                reason_block=reason_block,
                ticket_number=incident.ticket_number,
                label=label,
                link=tracking_link(incident.ticket_number),
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[incident.reporter_email.strip()],
            fail_silently=False,
        )
    except Exception as error:  # noqa: BLE001 - mail errors can hold the address
        logger.warning(
            "Status email for %s was not sent (%s).",
            incident.ticket_number,
            type(error).__name__,
        )
        return False
    return sent == 1