"""Emails about a Service Completion Certificate.

Same rule as every other email in this project: nothing here may fail the
action that triggered it. An error is logged by type only (never an address)
and swallowed. The look follows the escalation email; only the words differ.
"""

import logging
import threading

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import connections
from django.template.loader import render_to_string

from ismp.report_email import _attach_logo

logger = logging.getLogger(__name__)

HTML_TEMPLATE = "ismp/emails/certificate.html"


def _person_name(user):
    if user is None:
        return "The Action Officer"
    profile = getattr(user, "profile", None)
    return (
        (profile.full_name if profile is not None else "")
        or user.get_username()
    )


def _context(certificate, heading, intro, note, button_label, link):
    ticket = certificate.service_request
    return {
        "heading": heading,
        "intro": intro,
        "note": note,
        "button_label": button_label,
        "link": link,
        "certificate_no": certificate.certificate_no,
        "request_number": certificate.request_number,
        "nature_of_work": certificate.nature_of_work,
        "department": certificate.department_name,
        "campus": certificate.campus_name,
        "officer_name": _person_name(certificate.officer),
        "work_completed_at": certificate.work_completed_at,
        "review_comment": certificate.review_comment,
        "status_display": certificate.get_status_display(),
        "requester": getattr(ticket, "reportedBy", "") or "",
    }


def _send(address, certificate, context):
    subject = f"{context['heading']} - {certificate.certificate_no}"
    body = "\n".join(
        [
            "Hello,",
            "",
            context["intro"],
            "",
            f"Certificate number: {context['certificate_no']}",
            f"Request number: {context['request_number']}",
            f"Work: {context['nature_of_work']}",
            f"Department: {context['department']}",
            f"Campus: {context['campus']}",
            f"Status: {context['status_display']}",
            "",
            context["note"],
            "",
            f"{context['button_label']}: {context['link']}",
            "",
            "GreenHill ISMP",
        ]
    )
    message = EmailMultiAlternatives(
        subject=subject,
        body=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[address],
    )
    message.attach_alternative(render_to_string(HTML_TEMPLATE, context), "text/html")
    _attach_logo(message)
    return message.send(fail_silently=False) == 1


def _send_to_user(user, certificate, context):
    """Email one person. Never raises; returns True only when it was sent."""

    try:
        if not settings.ISMP_CERTIFICATE_EMAILS:
            return False
        if user is None or not user.is_active:
            return False
        address = (user.email or "").strip()
        if not address:
            return False
        return _send(address, certificate, context)
    except Exception as error:  # noqa: BLE001 - never break the workflow
        logger.warning(
            "Certificate email for %s was not sent (%s).",
            getattr(certificate, "certificate_no", None),
            type(error).__name__,
        )
        return False


def _in_background(target, *args):
    """Send in a thread so the person signing never waits on mail."""

    def run():
        try:
            target(*args)
        finally:
            connections.close_all()

    threading.Thread(target=run, daemon=True).start()


def send_to_officer_to_sign(certificate):
    from ismp.certificates import staff_link

    context = _context(
        certificate,
        "Completion certificate ready to review and sign",
        "The work on this request is marked done, so its completion "
        "certificate has been prepared for you.",
        "Check the work done, add anything missing, then sign it. "
        "It then goes to your department's Supervisor for approval.",
        "Review and sign",
        staff_link(certificate),
    )
    _in_background(_send_to_user, certificate.officer, certificate, context)


def send_to_supervisor_to_sign(certificate):
    from ismp.certificates import STEP_SUPERVISOR, staff_link, step_recipients

    context = _context(
        certificate,
        "Certificate waiting for your signature",
        f"{_person_name(certificate.officer)} signed off the work on this "
        "request. It needs your review and signature.",
        "Add your review comment, then sign it. It then goes to the Head of "
        "Department for the final signature.",
        "Review and sign",
        staff_link(certificate),
    )
    recipients = list(step_recipients(certificate, STEP_SUPERVISOR))

    def run():
        for person in recipients:
            _send_to_user(person, certificate, context)

    _in_background(run)


def send_to_head_to_sign(certificate):
    from ismp.certificates import STEP_HEAD, staff_link, step_recipients

    context = _context(
        certificate,
        "Certificate waiting for the Head of Department",
        f"{_supervisor_name(certificate)} verified the work on this request. "
        "It needs the Head of Department's signature.",
        "Add your comment and sign to issue the certificate, so the Action "
        "Officer can download it.",
        "Review and sign",
        staff_link(certificate),
    )
    recipients = list(step_recipients(certificate, STEP_HEAD))

    def run():
        for person in recipients:
            _send_to_user(person, certificate, context)

    _in_background(run)


def _supervisor_name(certificate):
    signature = certificate.signatures.filter(
        role="supervisor",
    ).first()
    return _person_name(getattr(signature, "user", None)) if signature else "Your supervisor"


def _head_name(certificate):
    signature = certificate.signatures.filter(
        role="head",
    ).first()
    return _person_name(getattr(signature, "user", None)) if signature else "The Head of Department"


def send_approved_to_officer(certificate):
    from ismp.certificates import staff_link

    context = _context(
        certificate,
        "Certificate issued - ready to download",
        f"{_head_name(certificate)} issued this certificate after "
        f"{_supervisor_name(certificate)} verified the work. It is now locked "
        "and ready to download as a PDF.",
        certificate.review_comment
        or "The work was marked as completed satisfactorily.",
        "Download the certificate",
        staff_link(certificate),
    )
    _in_background(_send_to_user, certificate.officer, certificate, context)


def send_returned_to_officer(certificate):
    from ismp.certificates import staff_link

    context = _context(
        certificate,
        "Certificate needs follow-up",
        "The work was sent back for follow-up before the certificate was issued.",
        certificate.review_comment
        or "Fix what was raised, then review and sign the certificate again.",
        "Open the certificate",
        staff_link(certificate),
    )
    _in_background(_send_to_user, certificate.officer, certificate, context)
