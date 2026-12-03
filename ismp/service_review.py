"""What an officer sees when they review a service request, and what they offer.

The review has three steps on the officer's screen: Review (what was asked
against what is available), Confirm (what the officer will offer), and Approve
(the requester is told). This module holds the facts for those steps.

What there is to compare depends on the kind of service:

* ``stock``: the quantity asked for against the quantity free;
* ``booking``: the calendar of the item or venue asked for;
* ``task``: the calendar and workload of the officer who will do the work.
"""

from datetime import timedelta, timezone as utc_zone

from django.utils import timezone

from ismp.auto_assignment import active_ticket_counts
from ismp.models import ServiceRequest
from ismp.request_stage import PENDING, lifecycle_stage
from ismp.resource_allocation import (
    is_borrowed,
    needs_stock,
    requested_quantity,
    requested_window,
)
from ismp.service_kinds import BOOKING, STOCK, TASK

# How far ahead the officer's calendar looks.
SCHEDULE_DAYS = 14


def effective_kind(ticket, stock=()):
    """The kind of review this request needs.

    The service says which kind it is. A service that says "task" is still
    treated as stock or a booking when the answers clearly ask for something
    to come back, or a venue on the register matches, so a service that was
    never classified is not reviewed the wrong way.
    """
    kind = getattr(getattr(ticket, "service", None), "fulfilment_kind", TASK)
    if kind in (STOCK, BOOKING):
        return kind
    if is_borrowed(ticket):
        return STOCK
    if stock and needs_stock(ticket, list(stock)):
        return BOOKING
    return TASK


def _iso(value):
    return value.astimezone(utc_zone.utc).isoformat() if value is not None else None


def provider_details(ticket, fallback=None):
    """Who provides the service, and how the requester can reach them."""
    user = ticket.assigned_to or fallback
    if user is None:
        return {"name": "", "email": "", "phone": "", "role": "", "department": ""}
    profile = getattr(user, "profile", None)
    name = (getattr(profile, "full_name", "") or "").strip() or user.get_full_name() or user.get_username()
    return {
        "name": name,
        "email": (user.email or "").strip(),
        "phone": (getattr(profile, "phone", "") or "").strip(),
        "role": getattr(profile, "role", "") or "",
        "department": ticket.department.name if ticket.department_id else "",
    }


def officer_schedule(ticket):
    """The officer's workload and the work already booked for them.

    ``slots`` are their approved tasks that have a time, over the next two
    weeks. ``clashes`` are the ones that overlap the time this request asked
    for, if it asked for one.
    """
    officer = ticket.assigned_to
    if officer is None:
        return {"open": 0, "waiting_review": 0, "slots": [], "clashes": []}

    now = timezone.now()
    open_count = active_ticket_counts([officer.pk]).get(officer.pk, 0)
    waiting = sum(
        1
        for other in ServiceRequest.objects.filter(
            assigned_to=officer, ticket_type="SERVICE", accepted_at__isnull=False, deleted_at__isnull=True
        ).exclude(pk=ticket.pk).exclude(status__in=("RESOLVED", "CLOSED"))
        if lifecycle_stage(other) == PENDING
    )
    booked = (
        ServiceRequest.objects.filter(
            assigned_to=officer,
            ticket_type="SERVICE",
            deleted_at__isnull=True,
            scheduled_start__isnull=False,
            scheduled_start__lt=now + timedelta(days=SCHEDULE_DAYS),
        )
        .exclude(pk=ticket.pk)
        .exclude(status__in=("RESOLVED", "CLOSED"))
        .order_by("scheduled_start")
    )
    slots = []
    for other in booked:
        end = other.scheduled_end or other.scheduled_start + timedelta(hours=1)
        if end < now:
            continue
        slots.append(
            {
                "ticket_number": other.ticketNumber,
                "title": other.title or other.category,
                "starts_at": other.scheduled_start,
                "ends_at": other.scheduled_end,
                "_end": end,
            }
        )

    asked_start, asked_end = requested_window(ticket)
    asked_start = asked_start or ticket.required_by
    clashes = []
    if asked_start is not None:
        asked_end = asked_end or asked_start + timedelta(hours=1)
        clashes = [
            slot for slot in slots if slot["starts_at"] < asked_end and slot["_end"] > asked_start
        ]
    for slot in slots:
        slot.pop("_end")
    clash_numbers = {slot["ticket_number"] for slot in clashes}
    return {
        "open": open_count,
        "waiting_review": waiting,
        "slots": slots,
        "clashes": [slot for slot in slots if slot["ticket_number"] in clash_numbers],
    }


def asked_summary(ticket):
    """What the requester asked for, in the terms an offer is compared against."""
    start, end = requested_window(ticket)
    return {
        "quantity": requested_quantity(ticket),
        "starts_at": start,
        "ends_at": end,
        "needed_by": ticket.required_by,
    }


def build_offer(ticket, kind, reserved, data):
    """The offer an approval makes, as saved on the request.

    ``reserved`` is what was set aside in the register, or None. ``data`` is
    what the officer sent: the times they will do the work, and a message.
    """
    asked = asked_summary(ticket)
    offered = {
        "item": (reserved or {}).get("name", ""),
        "code": (reserved or {}).get("code", ""),
        "quantity": (reserved or {}).get("quantity"),
        "starts_at": _iso((reserved or {}).get("starts_at")),
        "ends_at": _iso((reserved or {}).get("ends_at")),
        "scheduled_start": _iso(data.get("scheduled_start")),
        "scheduled_end": _iso(data.get("scheduled_end")),
    }
    return {
        "kind": kind,
        "asked": {
            "quantity": asked["quantity"],
            "starts_at": _iso(asked["starts_at"]),
            "ends_at": _iso(asked["ends_at"]),
            "needed_by": _iso(asked["needed_by"]),
        },
        "offered": offered,
        "message": (data.get("message") or "").strip(),
    }
