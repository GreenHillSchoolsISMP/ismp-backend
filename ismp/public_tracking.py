"""Public-safe pieces of the tracking response.

Progress and updates reuse the same builders as the signed-in screens, so the
frontend reads one format. This module adds only the handler and a shortened
title, both built so that nothing staff typed leaves it.
"""

from ismp.ticket_progress_tracker import get_tracker_progress
from ismp.ticket_updates import _timeline

TITLE_LIMIT = 40


def _first_name(user):
    """First word of the profile's full name, or None.

    Never falls back to the username, which can be an email or an ID.
    """
    if user is None:
        return None
    profile = getattr(user, "profile", None)
    full_name = (profile.full_name if profile is not None else "").strip()
    if not full_name or "@" in full_name:
        return None
    return full_name.split()[0]


def public_handler(incident):
    """Who is handling the ticket: first name and department, or None."""
    first_name = _first_name(incident.assigned_to)
    if first_name is None:
        return None
    department = incident.department
    return {
        "first_name": first_name,
        "role": department.name if department else None,
    }


def public_title(incident):
    """The title, cut to 40 characters so long free text stays out."""
    title = (incident.title or "").strip()
    if len(title) <= TITLE_LIMIT:
        return title
    return title[:TITLE_LIMIT].rstrip() + "…"


def public_progress(incident):
    return {
        **get_tracker_progress("incident", incident),
        "handler": public_handler(incident),
        "updates": _timeline("incident", incident),
    }