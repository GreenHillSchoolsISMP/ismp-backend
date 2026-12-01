"""Tell the right person whenever something happens to a ticket.

Every action on a ticket (picked up, assigned, reassigned, status changed,
priority changed, transferred, reopened, closed, noted, rated) is announced to
the people it concerns:

* an in-app notification, shown on their Notifications page,
* an email, unless they turned ticket updates off or have no address, and
* a line in the ticket's internal notes saying who was told and how, so the
  team can see that the message went out. Requesters never see internal notes.

Most of this is driven from the audit trail: ``record_audit`` calls
``on_audit`` for every entry. A few things that are not audit entries (a note
added, a reopening, a rating, a transfer) call ``announce`` directly.

Nothing here may break the action it describes. ``announce`` runs in its own
savepoint, logs what went wrong and carries on, and emails are sent only after
the surrounding transaction commits, in a background thread.
"""

import logging
from dataclasses import dataclass
from functools import partial
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.template.loader import render_to_string

from ismp import requester_email as mail
from ismp.models import Notification, TicketAuditEntry, WorkNote
from ismp.priority_labels import PRIORITY_LABELS

logger = logging.getLogger(__name__)

EVENT_TEMPLATE = "ismp/emails/requester_event.html"

OFFICER = "Campus Action Officer"
HIERARCHY = {"Department Supervisor", "Department Head", "Administrator"}

STATUS_WORDS = {
    "OPEN": "Open",
    "SUBMITTED": "Submitted",
    "PENDING_APPROVAL": "Pending approval",
    "IN_PROGRESS": "In progress",
    "PENDING": "On hold",
    "PENDING_PARTS": "On hold",
    "REOPENED": "Reopened",
    "RESOLVED": "Resolved",
    "CLOSED": "Closed",
}


@dataclass
class Target:
    """One person to tell, and what to tell them."""

    user: object
    label: str  # "assignee", "requester", ...
    headline: str
    detail: str
    in_app: bool = True
    email: bool = True
    # True when another part of the system already sent it (the requester's
    # status email, say). It is then only listed in the internal note.
    already_sent: bool = False
    # True when the in-app notice is created by the action itself, so it is not
    # created again here but is still true to say in the internal note.
    in_app_exists: bool = False


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------


def _number(kind, ticket):
    return ticket.ticket_number if kind == "incident" else ticket.ticketNumber


def _title(kind, ticket):
    if kind == "incident":
        return ticket.title
    return ticket.title or ticket.category or ""


def _noun(kind):
    return mail.NOUN[kind]


def person_name(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    full = (profile.full_name if profile is not None else "") or ""
    return full.strip() or user.get_username()


def link_for(user, kind, number):
    """The page that opens this ticket for this person's role."""
    base = (getattr(settings, "ISMP_PUBLIC_URL", "") or "").rstrip("/")
    safe = quote(number, safe="")
    role = ""
    try:
        role = user.profile.role
    except Exception:  # noqa: BLE001 - no profile means a plain requester
        role = ""
    if role == OFFICER:
        return f"{base}/officer/tickets/{safe}"
    if role in HIERARCHY:
        if kind == "incident":
            return f"{base}/incidents/{safe}"
        return f"{base}/dashboard/tickets/{safe}"
    return f"{base}/requests/{safe}"


def _email_will_be_sent(user):
    return bool(
        mail._status_emails_enabled()
        and mail._recipient(user) is not None
        and mail._wants_ticket_updates(user)
    )


def _how(sent_in_app, sent_email):
    if sent_in_app and sent_email:
        return "by email and in the app"
    if sent_email:
        return "by email"
    if sent_in_app:
        return "in the app"
    return ""


# --------------------------------------------------------------------------
# Sending
# --------------------------------------------------------------------------


def announce(kind, ticket, targets, actor=None, write_note=True):
    """Tell each target, and record in the internal notes that it was done.

    Safe to call inside a transaction: it uses a savepoint, and never raises.
    """
    try:
        with transaction.atomic():
            _announce(kind, ticket, targets, actor, write_note)
    except Exception:
        logger.exception("Ticket notifications could not be sent.")


def _announce(kind, ticket, targets, actor, write_note):
    number = _number(kind, ticket)
    title = _title(kind, ticket)
    actor_id = getattr(actor, "pk", None)

    seen = set()
    told = []  # (target, sent_in_app, sent_email)
    for target in targets:
        user = target.user
        if user is None or not getattr(user, "is_active", True):
            continue
        # People are not told about what they just did themselves.
        if user.pk == actor_id or user.pk in seen:
            continue
        seen.add(user.pk)

        sent_in_app = target.in_app or target.already_sent or target.in_app_exists
        will_email = (target.email or target.already_sent) and _email_will_be_sent(user)

        if target.in_app and not target.already_sent:
            Notification.objects.create(
                user=user,
                kind="ticket",
                title=target.headline[:200],
                message=target.detail,
                ticket_number=number,
            )
        if target.email and not target.already_sent and will_email:
            transaction.on_commit(
                partial(
                    mail._dispatch,
                    deliver_event_email,
                    user.pk,
                    kind,
                    number,
                    title,
                    target.headline,
                    target.detail,
                )
            )
        told.append((target, sent_in_app, will_email))

    if write_note and told:
        _write_note(kind, ticket, told)


def _write_note(kind, ticket, told):
    parts = []
    for target, in_app, emailed in told:
        how = _how(in_app, emailed)
        if how:
            parts.append(f"{person_name(target.user)} ({target.label}) {how}")
    if not parts:
        return
    headline = told[0][0].headline
    body = f"{headline}. Told {'; '.join(parts)}."
    owner = {"incident": ticket} if kind == "incident" else {"service_request": ticket}
    WorkNote.objects.create(author=None, body=body[:4900], **owner)


def deliver_event_email(user_id, kind, number, title, headline, detail):
    """Build and send one event email. Runs after commit, off the request."""
    user = get_user_model().objects.filter(pk=user_id).first()
    address = mail._recipient(user) if user is not None else None
    if address is None:
        logger.warning("No event email for %s: no usable email address.", number)
        return
    url = link_for(user, kind, number)
    context = {
        "ticket_number": number,
        "ticket_title": title,
        "heading": headline,
        "intro": detail,
        "app_url": url,
        "cta_label": "Open the ticket",
    }
    html = render_to_string(EVENT_TEMPLATE, context)
    text = (
        f"{headline}\n\n{detail}\n\nTicket number: {number}\n"
        f"Open the ticket: {url}\n\n"
        "You are receiving this email because this ticket concerns you in "
        "GreenHill ISMP."
    )
    try:
        subject = headline if number in headline else f"{number}: {headline}"
        mail._send(address, subject[:200], html, text)
    except Exception:
        logger.exception("The event email for %s was not sent.", number)
        return
    logger.info("Event email for %s was sent.", number)


# --------------------------------------------------------------------------
# Driven from the audit trail
# --------------------------------------------------------------------------


def _assignee(ticket):
    return getattr(ticket, "assigned_to", None)


def _requester(ticket):
    return getattr(ticket, "requester", None)


def _by(entry):
    return f" by {entry.actor_name}" if entry.actor_name else ""


def _reason(entry):
    return f" Reason: {entry.reason}" if entry.reason else ""


def _status_word(value):
    return STATUS_WORDS.get(value, value.replace("_", " ").capitalize())


def _requester_status_target(kind, ticket, entry):
    """The requester's status email and notification already exist; list them."""
    requester = _requester(ticket)
    stages = mail.STAGES[kind]
    stage = stages.get(entry.new_value)
    if requester is None or stage is None or stages.get(entry.old_value) == stage:
        return None
    return Target(
        requester,
        "requester",
        f"Ticket {_number(kind, ticket)} is now {stage}",
        "",
        already_sent=True,
    )


def targets_for(kind, ticket, entry):
    """The targets an audit entry calls for. Empty for actions with none."""
    action = entry.action
    number = _number(kind, ticket)
    title = _title(kind, ticket)
    noun = _noun(kind)
    assignee, requester = _assignee(ticket), _requester(ticket)
    targets = []

    if action == TicketAuditEntry.ACTION_REASSIGNED:
        new_name = person_name(assignee)
        if assignee is not None:
            targets.append(
                Target(
                    assignee,
                    "new assignee",
                    f"Ticket {number} was assigned to you",
                    f'"{title}" was assigned to you{_by(entry)}.{_reason(entry)}',
                    in_app=False,  # the reassign view already notifies them
                    in_app_exists=True,
                )
            )
        if entry.old_value:
            previous = (
                get_user_model().objects.filter(username=entry.old_value).first()
            )
            if previous is not None:
                targets.append(
                    Target(
                        previous,
                        "previous assignee",
                        f"Ticket {number} was reassigned",
                        f'"{title}" was moved to {new_name}{_by(entry)}.{_reason(entry)}',
                        in_app=False,
                        in_app_exists=True,
                    )
                )
        if requester is not None and assignee is not None:
            targets.append(
                Target(
                    requester,
                    "requester",
                    f"Your {noun} is now handled by {new_name}",
                    f'"{title}" was assigned to {new_name}.',
                )
            )

    elif action == TicketAuditEntry.ACTION_AUTO_ASSIGNED and assignee is not None:
        targets.append(
            Target(
                assignee,
                "assignee",
                f"Ticket {number} was assigned to you",
                f'"{title}" was automatically assigned to you. Open it and accept it to start work.',
                in_app=False,
                in_app_exists=True,
            )
        )

    elif action == TicketAuditEntry.ACTION_PRIORITY_CHANGED:
        old = PRIORITY_LABELS.get(entry.old_value, entry.old_value)
        new = PRIORITY_LABELS.get(entry.new_value, entry.new_value)
        if assignee is not None:
            targets.append(
                Target(
                    assignee,
                    "assignee",
                    f"Priority of {number} is now {new}",
                    f'"{title}" changed from {old} to {new}{_by(entry)}.{_reason(entry)}',
                )
            )
        if requester is not None:
            targets.append(
                Target(
                    requester,
                    "requester",
                    f"The priority of your {noun} is now {new}",
                    f'"{title}" changed from {old} to {new}.',
                )
            )

    elif action == TicketAuditEntry.ACTION_STATUS_CHANGED:
        word = _status_word(entry.new_value)
        by_requester = (
            requester is not None and entry.actor_id and entry.actor_id == requester.pk
        )
        # A reopening made by the requester, or by a reporter with no account,
        # is announced by the reopen flow itself.
        reopened_by_requester = (
            entry.old_value == "RESOLVED"
            and entry.new_value in ("OPEN", "IN_PROGRESS", "PENDING", "PENDING_PARTS", "REOPENED")
            and (by_requester or entry.actor_id is None)
        )
        if reopened_by_requester:
            pass
        elif by_requester:
            # A requester reopening is announced by the reopen flow. Confirming
            # that it is fixed tells the person who did the work.
            if entry.new_value == "CLOSED" and assignee is not None:
                targets.append(
                    Target(
                        assignee,
                        "assignee",
                        f"Ticket {number} was confirmed and closed",
                        f'The requester confirmed "{title}" is sorted, so it is closed.',
                    )
                )
        else:
            # Only a person changing the status tells the assignee; changes the
            # system makes on its own have their own notices.
            if assignee is not None and entry.actor_id is not None:
                targets.append(
                    Target(
                        assignee,
                        "assignee",
                        f"Ticket {number} is now {word}",
                        f'"{title}" was set to {word}{_by(entry)}.{_reason(entry)}',
                    )
                )
            listed = _requester_status_target(kind, ticket, entry)
            if listed is not None:
                targets.append(listed)

    elif action == TicketAuditEntry.ACTION_AUTO_CLOSED and assignee is not None:
        targets.append(
            Target(
                assignee,
                "assignee",
                f"Ticket {number} was closed automatically",
                f'"{title}" closed itself because the requester did not reply in time.',
            )
        )

    return targets


def on_audit(kind, ticket, entry):
    """Called by ``record_audit`` for every entry. Never raises."""
    try:
        if entry.action not in HANDLED_ACTIONS:
            return
        targets = targets_for(kind, ticket, entry)
        if not targets:
            return
        actor = entry.actor
        announce(kind, ticket, targets, actor=actor)
    except Exception:
        logger.exception("Ticket notifications could not be worked out.")


HANDLED_ACTIONS = {
    TicketAuditEntry.ACTION_REASSIGNED,
    TicketAuditEntry.ACTION_AUTO_ASSIGNED,
    TicketAuditEntry.ACTION_PRIORITY_CHANGED,
    TicketAuditEntry.ACTION_STATUS_CHANGED,
    TicketAuditEntry.ACTION_AUTO_CLOSED,
}


# --------------------------------------------------------------------------
# Called directly where there is no audit entry
# --------------------------------------------------------------------------


def announce_transfer(kind, ticket, actor, summary, reason, previous_assignee=None, new_team=()):
    """The ticket was moved to another campus, department or category.

    The team notices (in the app) are sent by the transfer itself, so the new
    team and the person who held the ticket get the email only.
    """
    number, title, noun = _number(kind, ticket), _title(kind, ticket), _noun(kind)
    targets = []
    requester = _requester(ticket)
    if requester is not None:
        targets.append(
            Target(
                requester,
                "requester",
                f"Your {noun} was moved",
                f'"{title}" was moved: {summary}.',
            )
        )
    why = f" Reason: {reason}" if reason else ""
    if previous_assignee is not None:
        targets.append(
            Target(
                previous_assignee,
                "previous assignee",
                f"Ticket {number} was transferred away",
                f'"{title}" was moved: {summary}.{why}',
                in_app=False,
            )
        )
    for user in new_team:
        targets.append(
            Target(
                user,
                "new team",
                f"Ticket {number} was transferred to you",
                f'"{title}" was moved: {summary}.{why}',
                in_app=False,
                in_app_exists=True,
            )
        )
    announce(kind, ticket, targets, actor=actor)


def _reopen_person(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    return (
        profile.full_name if profile is not None else ""
    ) or user.get_username()


def reopen_message(kind, ticket, reason, user, previous_holder=None):
    """The headline and detail for one person told about a reopen."""
    number, title = _number(kind, ticket), _title(kind, ticket)
    if previous_holder is not None and user.pk == previous_holder.pk:
        return (
            f"Ticket {number} was reopened",
            f'The requester reopened "{title}" because it is not fixed. '
            f'Reason: "{reason}". It has been sent to the next tier to be '
            "reassigned.",
        )
    detail = f'The requester reopened "{title}". Reason: "{reason}".'
    if previous_holder is not None:
        detail += f" Last handled by {_reopen_person(previous_holder)}."
    detail += " Please assign it to an officer."
    return f"Ticket {number} was reopened and needs assigning", detail


def announce_reopened(
    kind, ticket, actor, recipients, reason, previous_holder=None
):
    """The requester reopened a resolved ticket (the in-app notice exists)."""
    targets = []
    for user in recipients:
        headline, detail = reopen_message(
            kind, ticket, reason, user, previous_holder
        )
        is_previous = (
            previous_holder is not None and user.pk == previous_holder.pk
        )
        targets.append(
            Target(
                user,
                "assignee" if is_previous else "team",
                headline,
                detail,
                in_app=False,
                in_app_exists=True,
            )
        )
    announce(kind, ticket, targets, actor=actor)


def announce_note(kind, ticket, author, body):
    """An internal note was added: tell whoever holds the ticket."""
    assignee = _assignee(ticket)
    if assignee is None:
        return
    number = _number(kind, ticket)
    snippet = body if len(body) <= 200 else body[:197] + "..."
    announce(
        kind,
        ticket,
        [
            Target(
                assignee,
                "assignee",
                f"New internal note on {number}",
                f"{person_name(author)}: {snippet}",
            )
        ],
        actor=author,
        write_note=False,
    )


def announce_rating(kind, ticket, rating, comment):
    """The requester rated how the ticket was handled."""
    assignee = _assignee(ticket)
    if assignee is None:
        return
    number = _number(kind, ticket)
    detail = f"Rated {rating} out of 5."
    if comment:
        detail += f' "{comment[:300]}"'
    announce(
        kind,
        ticket,
        [Target(assignee, "resolver", f"{number} was rated {rating}/5", detail)],
        actor=None,
    )

