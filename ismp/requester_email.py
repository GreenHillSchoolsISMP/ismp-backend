"""Emails to signed-in requesters.

Public reporters are handled by ``ismp.status_email`` and
``send_report_confirmation`` and are not touched here. This module covers
tickets raised by a signed-in user (``ticket.requester``), for both incidents
and service requests:

* a confirmation email when the ticket is created, and
* a status email when the ticket moves to a stage the requester should hear
  about.

Nothing here may ever break a ticket. Every entry point catches and logs its
own errors, and the mail is sent only after the surrounding transaction has
committed, in a background thread, so the request never waits on the mail
server and a rolled-back change is never announced.
"""

import logging
import threading
from email.message import MIMEPart
from functools import partial
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.db import connection, transaction
from django.template.loader import render_to_string

from ismp.models import (
    Incident,
    RequesterEmailLog,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)

logger = logging.getLogger(__name__)

# Raw status -> the stage name the requester sees. A status that is not listed
# sends nothing (OPEN is covered by the confirmation email).
INCIDENT_STAGES = {
    "IN_PROGRESS": "In progress",
    "PENDING": "On hold",
    "PENDING_PARTS": "On hold",
    "RESOLVED": "Resolved",
    "REOPENED": "Reopened",
    "CLOSED": "Closed",
}
SERVICE_STAGES = {
    "SUBMITTED": "Submitted",
    "IN_PROGRESS": "In progress",
    "PENDING_PARTS": "On hold",
    "PENDING_APPROVAL": "Pending approval",
    "RESOLVED": "Resolved",
    "REOPENED": "Reopened",
    "CLOSED": "Closed",
}
STAGES = {"incident": INCIDENT_STAGES, "service": SERVICE_STAGES}
NOUN = {"incident": "report", "service": "request"}

HEADINGS = {
    "Submitted": "Your request has been submitted.",
    "In progress": "Your {noun} is in progress.",
    "On hold": "Your {noun} is on hold.",
    "Pending approval": "Your request needs approval.",
    "Resolved": "Your {noun} has been resolved.",
    "Reopened": "Your {noun} has been reopened.",
    "Closed": "Your {noun} is closed.",
    "Declined": "Your {noun} was declined.",
    # Service requests only. A service is not "fixed", it is provided.
    "Completed": "Your {noun} has been completed.",
    "Returned": "Your return has been recorded.",
    "Provided": "Your request is ready.",
    "Approved": "Your {noun} has been approved.",
    "Forwarded": "Please use the procurement system.",
}
INTROS = {
    "Submitted": (
        "Your request has been submitted and is waiting for {team} "
        "to pick it up."
    ),
    "In progress": "{Team} has started working on your {noun}.",
    "On hold": "Work on your {noun} is paused for now.",
    "Pending approval": (
        "Your request needs approval before work can start. "
        "We will email you again when it moves on."
    ),
    "Resolved": (
        "{Team} has marked your {noun} as resolved. If it is not fixed, "
        "open the ticket and reopen it. If we do not hear from you, it "
        "closes automatically 48 hours after it was resolved."
    ),
        "Reopened": (
        "Thank you for telling us the problem is not fixed. Your {noun} "
        "has been sent to the team lead, who will assign someone to it. "
        "We will email you again when work starts."
    ),
    "Closed": "Your {noun} is now closed. Thank you for letting us know.",
    "Declined": (
        "{Team} could not go ahead with your {noun}. The reason is below. "
        "You are welcome to send a new request if it still applies."
    ),
    "Completed": (
        "{Team} has finished your {noun}. Please confirm you received what "
        "you asked for. If something is missing or not right, open the "
        "request and reopen it. If we do not hear from you, it closes "
        "automatically 48 hours after it was completed."
    ),
    "Returned": (
        "{Team} has recorded the return of your {item}. Thank you. Nothing "
        "more is needed."
    ),
    "Provided": "{Team} has handed over: {item}. {bring_back}",
    "Approved": (
        "{Team} has approved your {noun}. What you asked for and what is "
        "being provided are below, with the person to contact if you need to."
    ),
    "Forwarded": (
        "{Team} cannot buy this through ISMP. Please submit your request in "
        "the procurement system, using the button below. We have closed it "
        "here."
    ),
}

# Wording that differs for a service request. Anything not listed here reads
# the same for a service as for an incident.
SERVICE_INTROS = {
    "Reopened": (
        "Thank you for telling us something was missing or wrong. Your "
        "{noun} has been sent to the team lead, who will assign someone to "
        "it. We will email you again when work starts."
    ),
}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


def _status_emails_enabled():
    """The ISMP_STATUS_EMAILS switch (on by default when it is not set)."""
    value = getattr(settings, "ISMP_STATUS_EMAILS", True)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _app_url(ticket_number):
    """Link that opens the ticket inside the app (not the public tracker)."""
    base = getattr(settings, "ISMP_PUBLIC_URL", "") or ""
    return f"{base.rstrip('/')}/requests/{quote(ticket_number, safe='')}"


def _recipient(user):
    """The user's email address, or None when it cannot be used."""
    if user is None or not getattr(user, "is_active", True):
        return None
    address = (user.email or "").strip()
    if not address:
        return None
    try:
        validate_email(address)
    except ValidationError:
        return None
    return address


def _wants_ticket_updates(user):
    """False only when the user switched ticket updates off in their profile."""
    preference = (
        UserProfile.objects.filter(user_id=user.pk)
        .values_list("notify_ticket_updates", flat=True)
        .first()
    )
    return preference is not False


def _ticket_number(kind, ticket):
    return ticket.ticket_number if kind == "incident" else ticket.ticketNumber


def _ticket_title(kind, ticket):
    if kind == "incident":
        return ticket.title
    return ticket.title or ticket.category


def _load_ticket(kind, pk):
    model = Incident if kind == "incident" else ServiceRequest
    return (
        model.objects.select_related("requester", "department")
        .filter(pk=pk)
        .first()
    )


def _team(ticket, fallback=""):
    department = getattr(ticket, "department", None)
    name = department.name if department is not None else fallback
    return name or ""


def _team_phrases(name):
    if name:
        return f"the {name} team", f"The {name} team"
    return "the team", "The team"

def _attach_logo(message):
    """Attach the logo as the inline image the template calls cid:ismp-logo."""
    path = (
        getattr(settings, "ISMP_EMAIL_LOGO_PATH", "")
        or Path(__file__).resolve().parent / "email_assets" / "ismp-logo.png"
    )
    try:
        logo = Path(path)
        subtype = {"png": "png", "jpg": "jpeg", "jpeg": "jpeg", "gif": "gif"}[
            logo.suffix.lstrip(".").lower()
        ]
        image = MIMEPart()
        image.set_content(
            logo.read_bytes(),
            maintype="image",
            subtype=subtype,
            disposition="inline",
            filename=logo.name,
            cid="<ismp-logo>",
        )
    except Exception:
        logger.exception("The email logo could not be attached.")
        return
    message.attach(image)


def _send(to_address, subject, html, text):
    message = EmailMultiAlternatives(
        subject=subject,
        body=text,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to_address],
    )
    message.attach_alternative(html, "text/html")
    _attach_logo(message)
    message.send(fail_silently=False)


def _run(job, *args):
    try:
        job(*args)
    except Exception:
        logger.exception("A requester email job failed.")
    finally:
        # A background thread owns its own database connection.
        connection.close()


def _dispatch(job, *args):
    """Run ``job`` in a background thread (tests replace this to run inline)."""
    threading.Thread(target=_run, args=(job, *args), daemon=True).start()


# --------------------------------------------------------------------------
# Confirmation email
# --------------------------------------------------------------------------


def send_requester_confirmation(user, ticket_number, title, category_name):
    """Queue the "we received it" email for a signed-in requester.

    Called from ``create_ticket_notification``. Never raises.
    """
    try:
        if user is None or not ticket_number:
            return
        transaction.on_commit(
            partial(
                _dispatch,
                deliver_confirmation,
                user.pk,
                ticket_number,
                title,
                category_name,
            )
        )
    except Exception:
        logger.exception(
            "The confirmation email for %s could not be queued.", ticket_number
        )


def deliver_confirmation(user_id, ticket_number, title, category_name):
    kind, ticket = "incident", Incident.objects.select_related(
        "requester", "department"
    ).filter(ticket_number=ticket_number).first()
    if ticket is None:
        kind, ticket = "service", ServiceRequest.objects.select_related(
            "requester", "department"
        ).filter(ticketNumber=ticket_number).first()
    # Only ever email the account that owns the ticket.
    if ticket is None or ticket.requester_id != user_id:
        return

    address = _recipient(ticket.requester)
    if address is None:
        return

    log, created = RequesterEmailLog.objects.get_or_create(
        kind=RequesterEmailLog.KIND_CONFIRMATION,
        ticket_number=ticket_number,
    )
    if not created:
        return

    noun = NOUN[kind]
    team_name = _team(ticket, category_name)
    team, _ = _team_phrases(team_name)
    context = {
        "ticket_number": ticket_number,
        "ticket_title": title or _ticket_title(kind, ticket),
        "department_name": team_name,
        "noun": noun,
        "app_url": _app_url(ticket_number),
        "heading": f"We’ve received your {noun}.",
        "intro": (
            f"Thank you. Your {noun} is now with {team}, and you can "
            "follow every step in GreenHill ISMP."
        ),
    }
    html = render_to_string("ismp/emails/requester_confirmation.html", context)
    text = (
        f"{context['heading']}\n\n{context['intro']}\n\n"
        f"Ticket number: {ticket_number}\n"
        f"Open your ticket: {context['app_url']}\n\n"
        "You are receiving this email because you submitted a "
        f"{noun} while signed in to GreenHill ISMP."
    )
    subject = f"We received your {noun}: {ticket_number}"
    try:
        _send(address, subject, html, text)
    except Exception:
        logger.exception(
            "The confirmation email for %s was not sent.", ticket_number
        )
        return
    log.sent = True
    log.save(update_fields=["sent"])


# --------------------------------------------------------------------------
# Status email
# --------------------------------------------------------------------------


def _approved(entry):
    """True for the entry that says an officer approved the request."""
    return entry.action == TicketAuditEntry.ACTION_REQUEST_APPROVED


def _closed_by_action(ticket, action):
    return (
        ticket.status == "CLOSED"
        and TicketAuditEntry.objects.filter(service_request=ticket, action=action).exists()
    )


def _forwarded(kind, ticket):
    """True when the officer sent this request to the procurement system."""
    return kind == "service" and _closed_by_action(
        ticket, TicketAuditEntry.ACTION_FORWARDED_TO_PROCUREMENT
    )

def _forward_note(ticket):
    """What the officer wrote when forwarding the request, without the standard sentence."""
    from ismp.request_lifecycle import FORWARDED_SUMMARY

    summary = (ticket.resolution_summary or "").strip()
    if not summary.startswith(FORWARDED_SUMMARY):
        return ""
    return summary[len(FORWARDED_SUMMARY):].strip()


def _moment_text(value):
    """An ISO time saved on an offer, as people read it."""
    from django.utils.dateparse import parse_datetime

    from ismp.booking_availability import _pretty

    parsed = parse_datetime(value) if isinstance(value, str) else None
    return _pretty(parsed) if parsed is not None else ""


def _offer_rows(ticket):
    """Rows of ``(label, asked, offered, changed)`` comparing the request to the offer."""
    offer = ticket.offer if isinstance(ticket.offer, dict) else {}
    if not offer:
        return []
    asked, offered, kind = offer.get("asked") or {}, offer.get("offered") or {}, offer.get("kind")
    rows = []

    def add(label, was, now, compare=True):
        was, now = was or "Not given", now or "Not given"
        rows.append((label, was, now, compare and was != now and was != "Not given"))

    if kind in ("stock", "booking") and offered.get("item"):
        # The request names the item loosely and the register names it exactly,
        # so the two are shown side by side and never flagged as a change.
        add("Item", ticket.title or ticket.category, offered["item"], compare=False)
    if kind == "stock":
        add(
            "Quantity",
            str(asked["quantity"]) if asked.get("quantity") else "",
            str(offered["quantity"]) if offered.get("quantity") else "",
        )
    if kind in ("stock", "booking"):
        add("From", _moment_text(asked.get("starts_at")), _moment_text(offered.get("starts_at")))
        add("Until", _moment_text(asked.get("ends_at")), _moment_text(offered.get("ends_at")))
    else:
        asked_when = _moment_text(asked.get("needed_by")) or _moment_text(asked.get("starts_at"))
        start_text = _moment_text(offered.get("scheduled_start"))
        end_text = _moment_text(offered.get("scheduled_end"))
        offered_when = f"{start_text} to {end_text}" if start_text and end_text else start_text
        # "Changed" compares the start only, like the Review window does.
        rows.append(
            (
                "When",
                asked_when or "Not given",
                offered_when or "Not given",
                bool(asked_when) and asked_when != start_text,
            )
        )
    # A row that says nothing on either side is not worth showing.
    return [row for row in rows if not (row[1] == "Not given" and row[2] == "Not given")]


def _handed_over(entry):
    """True for the entry that says a lent item was handed to the requester."""
    return entry.action == TicketAuditEntry.ACTION_REQUEST_PROVIDED


def _closed_at_return(kind, ticket):
    """True when a returned item closed this service request with it."""
    return (
        kind == "service"
        and ticket.status == "CLOSED"
        and TicketAuditEntry.objects.filter(
            service_request=ticket,
            action=TicketAuditEntry.ACTION_CLOSED_AT_RETURN,
        ).exists()
    )


def _lent_item(ticket):
    """The name of the item lent for this request and when it is due back."""
    allocation = (
        ticket.allocations.select_related("resource").order_by("-id").first()
    )
    if allocation is None:
        return "item", None
    return allocation.resource.name, allocation.ends_at


def notify_requester_status_change(kind, ticket, entry):
    """Queue a status email for the signed-in requester. Never raises.

    ``kind`` is "incident" or "service", as in ``record_status_change``.
    """
    try:
        if ticket.requester_id is None:
            return  # a report made without signing in: the public emails cover it
        if not _status_emails_enabled():
            logger.info("Status emails are switched off (ISMP_STATUS_EMAILS).")
            return
        stages = STAGES[kind]
        if _handed_over(entry):
            stage = "Provided"
        elif _approved(entry):
            stage = "Approved"
        else:
            stage = stages.get(entry.new_value)
        if stage is None:
            return
        # Moving between two holds is not a second email.
        if not (_handed_over(entry) or _approved(entry)) and stages.get(entry.old_value) == stage:
            return
        transaction.on_commit(
            partial(_dispatch, deliver_status, kind, ticket.pk, entry.pk)
        )
    except Exception:
        logger.exception("A status email could not be queued.")


def deliver_status(kind, ticket_id, entry_id):
    entry = TicketAuditEntry.objects.filter(pk=entry_id).first()
    ticket = _load_ticket(kind, ticket_id)
    if entry is None or ticket is None or ticket.requester_id is None:
        return

    if _handed_over(entry):
        stage = "Provided"
    elif _approved(entry):
        stage = "Approved"
    else:
        stage = STAGES[kind].get(entry.new_value)
    if kind == "service" and not (_handed_over(entry) or _approved(entry)):
        # A returned item, or a request sent to procurement, closes the request
        # in one go, so a single email covers both steps.
        returned = _closed_at_return(kind, ticket)
        forwarded = _forwarded(kind, ticket)
        if entry.new_value == "RESOLVED":
            if returned or forwarded:
                return
            stage = "Completed"
        elif entry.new_value == "CLOSED" and returned:
            stage = "Returned"
        elif entry.new_value == "CLOSED" and forwarded:
            stage = "Forwarded"
    user = ticket.requester
    address = _recipient(user)
    ticket_number = _ticket_number(kind, ticket)
    # Say why nobody was emailed, without writing the address down.
    if stage is None:
        return
    if address is None:
        logger.warning(
            "No status email for %s: the requester has no usable email address.",
            ticket_number,
        )
        return
    if not _wants_ticket_updates(user):
        logger.info(
            "No status email for %s: the requester turned ticket updates off.",
            ticket_number,
        )
        return

    log, created = RequesterEmailLog.objects.get_or_create(
        audit_entry=entry,
        defaults={
            "kind": RequesterEmailLog.KIND_STATUS,
            "ticket_number": ticket_number,
            "status": entry.new_value or ("APPROVED" if _approved(entry) else "PROVIDED"),
        },
    )
    if not created:
        return

    noun = NOUN[kind]
    team_name = _team(ticket)
    team, team_cap = _team_phrases(team_name)
    reason = ""
    reason_title = "Why it is on hold."
    if stage == "On hold":
        reason = (entry.reason or "").strip()
    # A declined request closes too, but "closed" would not say that it was
    # refused or why, so it gets its own words and the officer's reason.
    declined = (
        kind == "service"
        and stage == "Closed"
        and getattr(ticket, "declined_at", None) is not None
    )
    if declined:
        stage = "Declined"
        reason = (getattr(ticket, "decline_reason", "") or "").strip()
        reason_title = "Why it was declined."
    finished = stage in ("Resolved", "Completed", "Returned")
    resolution = ""
    if finished:
        resolution = (getattr(ticket, "resolution_summary", "") or "").strip()
    resolution_title = "What was done."
    resolution_line = f"Resolution: {resolution}"
    if stage == "Returned":
        resolution_title = "What came back."
    if stage in ("Completed", "Returned"):
        resolution_line = f"{resolution_title} {resolution}"

    item, due_back = "", None
    if stage in ("Provided", "Returned"):
        item, due_back = _lent_item(ticket)
    bring_back = "Please bring back what you borrowed when you are done so the next person can use it."
    if due_back is not None:
        from ismp.booking_availability import _pretty

        bring_back = (
            f"Please bring back what you borrowed by {_pretty(due_back)} so the next "
            "person can use it."
        )
    if stage == "Provided":
        allocation = ticket.allocations.order_by("-id").first()
        if allocation is not None:
            item = f"{allocation.quantity} × {item}"

    provider, offer_rows, offer_message = None, [], ""
    if stage == "Approved":
        from ismp.service_review import provider_details

        provider = provider_details(ticket, ticket.approved_by)
        offer_rows = _offer_rows(ticket)
        offer_message = ((ticket.offer or {}).get("message") or "").strip()

    intros = {**INTROS, **(SERVICE_INTROS if kind == "service" else {})}
    context = {
        "ticket_number": ticket_number,
        "ticket_title": _ticket_title(kind, ticket),
        "department_name": team_name,
        "noun": noun,
        "app_url": _app_url(ticket_number),
        "stage_label": stage,
        "heading": HEADINGS[stage].format(noun=noun, item=item),
        "intro": intros[stage].format(
            noun=noun, team=team, Team=team_cap, item=item, bring_back=bring_back
        ),
        "reason": reason,
        "reason_title": reason_title,
        "resolution": resolution,
        "resolution_title": resolution_title,
        "provider": provider,
        "offer_rows": offer_rows,
        "offer_message": offer_message,
    }
    if stage in ("Provided", "Returned"):
        booked = ticket.allocations.select_related("resource").order_by("-id").first()
        if booked is not None and booked.resource.is_bookable and booked.resource.resource_type != "VEHICLE":
            from ismp.booking_availability import _pretty

            room = booked.resource.name
            if stage == "Provided":
                span = f"from {_pretty(booked.starts_at)}"
                finish = ""
                if booked.ends_at:
                    span += f" to {_pretty(booked.ends_at)}"
                    finish = f" and finish by {_pretty(booked.ends_at)}"
                context["heading"] = "Your booking is ready."
                context["intro"] = (
                    f"{team_cap} has booked {room} for you {span}. It is ready to use. "
                    f"Please leave it as you found it{finish} so the next person can use it."
                )
            else:
                context["heading"] = "Your booking is complete."
                context["intro"] = (
                    f"{team_cap} has marked your booking of {room} as finished. "
                    "Thank you. Nothing more is needed."
                )
                context["stage_label"] = "Finished"
                context["resolution_title"] = "What was done."
                resolution_line = f"What was done. {resolution}"
        elif booked is not None and booked.resource.is_bookable and stage == "Provided":
            from ismp.booking_availability import _pretty

            finish = f" by {_pretty(booked.ends_at)}" if booked.ends_at else " when the trip is over"
            context["heading"] = "Your vehicle is ready."
            context["intro"] = (
                f"{team_cap} has made {booked.resource.name} ready for your trip. "
                f"Please return it{finish} so the next group can use it."
            )
    if stage == "Forwarded":
        context["cta_url"] = getattr(settings, "ISMP_PROCUREMENT_URL", "") or context["app_url"]
        context["cta_label"] = "Open the procurement system"
        context["offer_message"] = _forward_note(ticket)
    if finished and stage != "Returned":
        # Imported here because ticket_feedback itself announces ratings.
        from ismp.ticket_feedback import feedback_link

        context["cta_url"] = feedback_link(ticket_number)
        # Asked to confirm.
        context["cta_label"] = {
            "Resolved": "Confirm your resolution",
            "Completed": "Confirm your request",
        }[stage]
    html = render_to_string("ismp/emails/requester_status.html", context)
    lines = [context["heading"], "", context["intro"], ""]
    if reason:
        lines += [f"{reason_title} {reason}", ""]
    if resolution:
        lines += [resolution_line, ""]
    if provider is not None:
        lines += ["Your contact: " + ", ".join(filter(None, [provider["name"], provider["email"], provider["phone"]])), ""]
        for label, was, now, _changed in offer_rows:
            lines.append(f"{label}: you asked for {was}; we are providing {now}")
        if offer_rows:
            lines.append("")
        if offer_message:
            lines += [f"Message from {provider['name'] or 'the team'}: {offer_message}", ""]

        if stage == "Forwarded" and context["offer_message"]:
            lines += [f"Note from the team: {context['offer_message']}", ""]
    lines += [
        f"Ticket number: {ticket_number}",
        f"Status: {stage}",
        (
            f"{context.get('cta_label', 'Open your ticket')}: "
            f"{context.get('cta_url', context['app_url'])}"
        ),
        "",
        (
            "You are receiving this email because you submitted a "
            f"{noun} while signed in to GreenHill ISMP."
        ),
    ]
    subject = f"{ticket_number}: {stage}"
    try:
        _send(address, subject, html, "\n".join(lines))
    except Exception:
        logger.exception(
            "The status email for %s was not sent.", ticket_number
        )
        return
    log.sent = True
    log.save(update_fields=["sent"])
    logger.info("Status email for %s was sent (%s).", ticket_number, stage)

