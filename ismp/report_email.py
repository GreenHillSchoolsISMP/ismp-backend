"""The confirmation email sent to a named public reporter.

It carries only the ticket number, the tracking code and a link to the
tracking page. It never includes the report's description, the reporter's
name, or anything staff wrote. Sending can never fail the report: any error
is logged (without the address) and reported back as "not sent".
"""

import logging
from urllib.parse import quote

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

logger = logging.getLogger(__name__)

SUBJECT = "We received your report {ticket_number}"

BODY = """\
Hello,

Thank you for reporting this to GreenHill. We have received your report.

Ticket number: {ticket_number}
Tracking code: {tracking_code}

To follow your report, open this link and enter your tracking code:
{link}

Keep this email. The tracking code is private: anyone who has it can see
the progress of your report, so please do not share it.

If you did not make this report, you can ignore this email.

GreenHill ISMP
"""


HTML_TEMPLATE = "ismp/emails/report_received.html"


def tracking_link(ticket_number):
    """The tracking page, with the ticket number filled in. Never the code."""
    base = settings.ISMP_PUBLIC_URL.rstrip("/")
    return f"{base}/report?ticket={quote(ticket_number)}"


def send_report_confirmation(incident, tracking_code):
    """Email the reporter their ticket number and tracking code.

    Returns True if the mail was handed to the mail server, otherwise False.
    Anonymous reports, and reports without an email, are never emailed.
    """
    address = (incident.reporter_email or "").strip()
    if incident.is_anonymous or not address or not tracking_code:
        return False

    try:
        ticket_number = incident.ticket_number
        link = tracking_link(ticket_number)
        message = EmailMultiAlternatives(
            subject=SUBJECT.format(ticket_number=ticket_number),
            body=BODY.format(
                ticket_number=ticket_number,
                tracking_code=tracking_code,
                link=link,
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[address],
        )
        # The styled version. Django escapes every value, and the context
        # holds only the same details the plain text carries.
        message.attach_alternative(
            render_to_string(
                HTML_TEMPLATE,
                {
                    "ticket_number": ticket_number,
                    "tracking_code": tracking_code,
                    "track_url": link,
                    "department_name": getattr(
                        incident.department, "name", ""
                    ),
                },
            ),
            "text/html",
        )
        sent = message.send(fail_silently=False)
    except Exception as error: # noqa: BLE001 - a mail failure must never fail the report
        # Log the type only: the message of a mail error can contain the
        # reporter's address.
        logger.warning(
            "Confirmation email for %s was not sent (%s).",
            incident.ticket_number,
            type(error).__name__,
        )
        return False

    return sent == 1