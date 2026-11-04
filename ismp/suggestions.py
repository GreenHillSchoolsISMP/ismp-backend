"""Helpers for the suggested-resolver list on unassigned tickets."""

from ismp.campus_queue import ROLE_OFFICER
from ismp.models import (
    Incident,
    Notification,
    SuggestedResolver,
    UserProfile,
)


def _owner(ticket):
    if isinstance(ticket, Incident):
        return {"incident": ticket}
    return {"service_request": ticket}


def _name(user):
    profile = getattr(user, "profile", None)
    return (
        profile.full_name if profile is not None else ""
    ) or user.get_username()


def _tell(user_ids, number, title, message):
    if not user_ids:
        return
    Notification.objects.bulk_create(
        [
            Notification(
                user_id=user_id,
                kind="ticket",
                title=title,
                message=message,
                ticket_number=number,
            )
            for user_id in user_ids
        ]
    )


def set_suggested(ticket, user_ids):
    """Replace the officers this ticket is suggested for."""
    owner = _owner(ticket)
    SuggestedResolver.objects.filter(**owner).delete()
    SuggestedResolver.objects.bulk_create(
        [
            SuggestedResolver(resolver_id=user_id, **owner)
            for user_id in dict.fromkeys(user_ids)
        ]
    )


def clear_suggested(ticket):
    """Remove the suggestions without telling anyone."""
    SuggestedResolver.objects.filter(**_owner(ticket)).delete()


def suggested_user_ids(ticket):
    return list(
        SuggestedResolver.objects.filter(**_owner(ticket)).values_list(
            "resolver_id", flat=True
        )
    )


def close_suggestions(
    ticket, picker, number, title, was_tagged=False, skip_user_ids=()
):
    """Clear the suggestions and tell the rest of the team it was picked up.

    The team is everyone the ticket was suggested for, plus every active
    officer of the ticket's campus and department when it had only been
    tagged to one officer (``was_tagged``). The picker is never notified, and
    neither is anyone in ``skip_user_ids`` (they get their own notice).
    """
    recipients = set(suggested_user_ids(ticket))
    if was_tagged:
        recipients |= set(
            UserProfile.objects.filter(
                role=ROLE_OFFICER,
                campus_id=ticket.campus_id,
                department_id=ticket.department_id,
                user__is_active=True,
            ).values_list("user_id", flat=True)
        )
    recipients.discard(picker.pk)
    recipients.difference_update(skip_user_ids)
    clear_suggested(ticket)

    name = _name(picker)
    _tell(
        sorted(recipients),
        number,
        f"Ticket {number} was picked up by {name}",
        f'"{title}" was picked up by {name}. It is no longer waiting.',
    )


def close_suggestions_on_reassign(ticket, assignee, number, title):
    """Clear the suggestions when a supervisor assigns a waiting ticket.

    The officers it was suggested for are told who it now belongs to, so
    they do not keep a stale "waiting" notice.
    """
    recipients = set(suggested_user_ids(ticket))
    recipients.discard(assignee.pk)
    clear_suggested(ticket)

    name = _name(assignee)
    _tell(
        sorted(recipients),
        number,
        f"Ticket {number} was assigned to {name}",
        f'"{title}" was assigned to {name} by a supervisor. '
        "It is no longer waiting.",
    )