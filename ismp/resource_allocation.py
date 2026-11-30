"""Units of a resource out on loan or set aside, and whether more can be.

A service request for something borrowed (it has a "return by" answer) can be
backed by a resource in the register. Approving it reserves units for the time
asked for; providing it issues them; completing it takes them back, with the
condition they came back in. Reserved and issued units are *held*: they cannot
be promised again for an overlapping time.

An issued allocation holds its units until they are returned, even past the
return time, because the units are still out. A reserved one holds them for
its own window only.

This module has the rules and the arithmetic. The endpoints that call it are
in ``request_lifecycle`` (approve, provide, complete, decline) and
``resources`` (the register).
"""

import re
from collections import defaultdict
from datetime import datetime
from datetime import timezone as dt_timezone

from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ismp.models import (
    Resource,
    ResourceAdjustment,
    ResourceAllocation,
    ServiceRequest,
)
from ismp.request_stage import PENDING, lifecycle_stage

HOLDING = ResourceAllocation.HOLDING

# The questions every "borrow" service asks (the BORROW block).
KEY_QUANTITY = "quantity"
KEY_FROM = "needed_from"
KEY_UNTIL = "return_by"
KEY_ITEM = "item"

CONDITIONS = {
    "good": ResourceAllocation.CONDITION_GOOD,
    "damaged": ResourceAllocation.CONDITION_DAMAGED,
    "lost": ResourceAllocation.CONDITION_LOST,
}

_FAR_FUTURE = datetime.max.replace(tzinfo=dt_timezone.utc)


# --- What a request asks for ------------------------------------------------


def _answers(ticket):
    answers = ticket.service_details
    return answers if isinstance(answers, dict) else {}


def is_borrowed(ticket):
    """Something that has to come back: the request gave a "return by" time."""
    return bool(_answers(ticket).get(KEY_UNTIL))


def _moment(value):
    """A date and time answer, as an aware datetime, or None."""
    if not value or not isinstance(value, str):
        return None
    parsed = parse_datetime(value)
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def requested_window(ticket):
    """``(starts_at, ends_at)`` the request asked for. Either may be None."""
    answers = _answers(ticket)
    return _moment(answers.get(KEY_FROM)), _moment(answers.get(KEY_UNTIL))


def requested_quantity(ticket):
    """How many units were asked for, or None when the answer is not a number."""
    value = _answers(ticket).get(KEY_QUANTITY)
    try:
        quantity = int(float(value))
    except (TypeError, ValueError):
        return None
    return quantity if quantity >= 1 else None


# --- Matching a request to a resource ---------------------------------------


def _words(text):
    """The words of a name, lower-cased and made singular, for matching."""
    words = set()
    for word in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.add(word)
    return words


def suggest_resource(ticket, resources):
    """The resource a request most likely means, or None.

    It looks at the item the requester picked and at the request title, and
    chooses a resource whose name shares all of its words with one of them
    ("Chairs" -> "Classroom chairs", "Projector" -> "Projectors"). It is only a
    suggestion: whoever approves can choose another.
    """
    answers = _answers(ticket)
    candidates = [
        _words(answers.get(KEY_ITEM) if isinstance(answers.get(KEY_ITEM), str) else ""),
        _words(ticket.title),
    ]
    best, best_score = None, 0.0
    for resource in resources:
        name = _words(resource.name)
        if not name:
            continue
        for words in candidates:
            if not words:
                continue
            shared = name & words
            if not shared or not (name <= words or words <= name):
                continue
            score = len(shared) / len(name | words)
            if score > best_score:
                best, best_score = resource, score
    return best


# --- Holds and capacity -----------------------------------------------------


def _window_overlap(start, end):
    """Allocations that hold units during ``[start, end)``.

    A reserved allocation holds them for its own window. An issued one holds
    them until it is returned, so only its start matters.
    """
    reserved = Q(status=ResourceAllocation.STATUS_RESERVED)
    issued = Q(status=ResourceAllocation.STATUS_ISSUED)
    if end is not None:
        reserved &= Q(starts_at__lt=end)
        issued &= Q(starts_at__lt=end)
    if start is not None:
        reserved &= Q(ends_at__isnull=True) | Q(ends_at__gt=start)
    return reserved | issued


def held_units(resource, start, end, exclude=None):
    """Units of the resource held at any time in ``[start, end)``."""
    allocations = ResourceAllocation.objects.filter(resource=resource).filter(
        _window_overlap(start, end)
    )
    if exclude is not None:
        allocations = allocations.exclude(pk=exclude)
    return allocations.aggregate(total=Sum("quantity"))["total"] or 0


def usable_units(resource):
    return max(resource.total_quantity - resource.under_repair_quantity, 0)


def free_units(resource, start, end):
    """Units free for the whole of ``[start, end)``: what a request may be given."""
    return max(usable_units(resource) - peak_holds(resource, start, end), 0)


def peak_holds(resource, start=None, end=None):
    """The most units held at the same moment, inside ``[start, end)`` if given.

    Two requests that hold units at different times do not add up, so this is
    the peak over time, not the sum.
    """
    allocations = list(
        ResourceAllocation.objects.filter(resource=resource).filter(
            _window_overlap(start, end)
        )
    )
    now = timezone.now()
    events = []
    for allocation in allocations:
        begins = allocation.starts_at
        if allocation.status == ResourceAllocation.STATUS_ISSUED:
            begins = min(begins, now)
            finishes = _FAR_FUTURE
        else:
            finishes = allocation.ends_at or _FAR_FUTURE
        if start is not None:
            begins = max(begins, start)
        if end is not None:
            finishes = min(finishes, end)
        if finishes <= begins:
            continue
        events.append((begins, 1, allocation.quantity))
        events.append((finishes, 0, allocation.quantity))
    # Ends sort before starts at the same instant: back-to-back loans do not clash.
    events.sort(key=lambda event: (event[0], event[1]))
    current = peak = 0
    for _, is_start, quantity in events:
        current += quantity if is_start else -quantity
        peak = max(peak, current)
    return peak


def held_now(resource_ids):
    """Units held at this moment, for each resource: what is "allocated"."""
    now = timezone.now()
    totals = defaultdict(int)
    allocations = ResourceAllocation.objects.filter(
        resource_id__in=resource_ids, status__in=HOLDING
    )
    for allocation in allocations:
        if allocation.status == ResourceAllocation.STATUS_RESERVED:
            if allocation.starts_at > now:
                continue
            if allocation.ends_at is not None and allocation.ends_at <= now:
                continue
        totals[allocation.resource_id] += allocation.quantity
    return totals


def pending_units(resources):
    """Units asked for by requests still waiting for a decision.

    A waiting request is not tied to a resource yet, so it is matched by name
    the same way the approval suggests one.
    """
    totals = defaultdict(int)
    resources = list(resources)
    if not resources:
        return totals
    by_place = defaultdict(list)
    for resource in resources:
        by_place[(resource.department_id, resource.campus_id)].append(resource)
    waiting = ServiceRequest.objects.filter(
        ticket_type="SERVICE",
        deleted_at__isnull=True,
        approved_at__isnull=True,
        declined_at__isnull=True,
        status__in=["SUBMITTED", "OPEN", "REOPENED"],
        department_id__in={key[0] for key in by_place},
        campus_id__in={key[1] for key in by_place},
    ).exclude(service_details={})
    for ticket in waiting:
        places = by_place.get((ticket.department_id, ticket.campus_id))
        quantity = requested_quantity(ticket)
        if not places or quantity is None or not is_borrowed(ticket):
            continue
        match = suggest_resource(ticket, places)
        if match is not None:
            totals[match.pk] += quantity
    return totals


# --- Reserving, issuing and taking back -------------------------------------


def reserve(resource, ticket, user, quantity, start, end, override_reason="", overridden_by=None):
    """Set units aside for an approved request."""
    return ResourceAllocation.objects.create(
        resource=resource,
        service_request=ticket,
        ticket_number=ticket.ticketNumber,
        quantity=quantity,
        starts_at=start or timezone.now(),
        ends_at=end,
        status=ResourceAllocation.STATUS_RESERVED,
        reserved_by=user,
        over_capacity=bool(override_reason),
        override_reason=override_reason,
        override_by=overridden_by if override_reason else None,
    )


def current_allocation(ticket):
    """The allocation of a request that still holds units, if it has one."""
    return (
        ResourceAllocation.objects.filter(service_request=ticket, status__in=HOLDING)
        .select_related("resource")
        .order_by("-id")
        .first()
    )


def issue(ticket, user, now):
    """The item is handed over."""
    allocation = current_allocation(ticket)
    if allocation is None or allocation.status != ResourceAllocation.STATUS_RESERVED:
        return allocation
    allocation.status = ResourceAllocation.STATUS_ISSUED
    allocation.issued_at = now
    allocation.issued_by = user
    allocation.save(update_fields=["status", "issued_at", "issued_by", "updated_at"])
    return allocation


def release(ticket):
    """The request was declined before anything left: free the reserved units."""
    return ResourceAllocation.objects.filter(
        service_request=ticket, status=ResourceAllocation.STATUS_RESERVED
    ).update(status=ResourceAllocation.STATUS_RELEASED, updated_at=timezone.now())


def give_back(ticket, user, now, condition="", note=""):
    """The units are back. A damaged unit goes for repair and a lost one leaves the stock.

    ``condition`` is "good", "damaged" or "lost", or empty when a request was
    closed another way and nobody checked.
    """
    allocation = current_allocation(ticket)
    if allocation is None:
        return None
    stored = CONDITIONS.get(condition, "")
    resource = Resource.objects.select_for_update().get(pk=allocation.resource_id)
    working = max(resource.total_quantity - resource.under_repair_quantity, 0)
    units = min(allocation.quantity, working) if stored in (
        ResourceAllocation.CONDITION_DAMAGED,
        ResourceAllocation.CONDITION_LOST,
    ) else 0

    if stored == ResourceAllocation.CONDITION_DAMAGED and units:
        resource.under_repair_quantity += units
        _note_adjustment(
            resource, user, ResourceAdjustment.KIND_REPAIR_STARTED, units,
            f"Came back damaged from {ticket.ticketNumber}",
        )
    elif stored == ResourceAllocation.CONDITION_LOST and units:
        resource.total_quantity -= units
        _note_adjustment(
            resource, user, ResourceAdjustment.KIND_LOST, units,
            f"Not returned from {ticket.ticketNumber}",
        )
    if units:
        resource.save(update_fields=["total_quantity", "under_repair_quantity", "updated_at"])

    allocation.status = ResourceAllocation.STATUS_RETURNED
    allocation.returned_at = now
    allocation.returned_by = user
    allocation.condition = stored
    allocation.return_note = note
    allocation.save(
        update_fields=["status", "returned_at", "returned_by", "condition", "return_note", "updated_at"]
    )
    return allocation


def _note_adjustment(resource, user, kind, quantity, reason):
    profile = getattr(user, "profile", None)
    ResourceAdjustment.objects.create(
        resource=resource,
        kind=kind,
        quantity=quantity,
        total_after=resource.total_quantity,
        under_repair_after=resource.under_repair_quantity,
        reason=reason,
        actor=user,
        actor_name=((profile.full_name if profile else "") or user.get_username())[:150],
        actor_role=profile.role if profile else "",
    )


# --- For the queue and the register -----------------------------------------


def allocation_summary(ticket):
    """What a request has set aside, for its row in the queue, or None."""
    allocations = list(ticket.allocations.all())
    if not allocations:
        return None
    allocation = max(
        allocations,
        key=lambda item: (item.status in HOLDING, item.pk),
    )
    return {
        "id": allocation.pk,
        "resource_id": allocation.resource_id,
        "resource": allocation.resource.name,
        "code": allocation.resource.code,
        "quantity": allocation.quantity,
        "status": allocation.status,
        "starts_at": allocation.starts_at,
        "ends_at": allocation.ends_at,
        "condition": allocation.condition,
        "over_capacity": allocation.over_capacity,
    }


def request_is_waiting(ticket):
    return lifecycle_stage(ticket) == PENDING
