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
from datetime import UTC, datetime, timedelta

from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ismp.models import (
    Resource,
    ResourceAdjustment,
    ResourceAllocation,
    SchedulingRule,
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

# Far enough to be "never", and still safe to add a few minutes to.
_FAR_FUTURE = datetime(9000, 1, 1, tzinfo=UTC)

# The setup time a venue keeps clear around a booking unless a rule says otherwise.
DEFAULT_BUFFER = 30

# The pairs of questions that give a request its time: when it starts, when it
# ends. The first pair is every borrowed item; the others are venue and bus bookings.
WINDOW_KEYS = (
    ("needed_from", "return_by"),
    ("start", "end"),
    ("from", "until"),
    ("departure", "return"),
)
# The questions that name the venue or vehicle a booking is for.
VENUE_KEYS = ("venue_wanted", "space_wanted", "venue", "room", "which_lab", "which_bus")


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
    for start_key, end_key in WINDOW_KEYS:
        start, end = _moment(answers.get(start_key)), _moment(answers.get(end_key))
        if start or end:
            return start, end
    return None, None


def has_window(ticket):
    """The request gave both a start and an end: it can be put on a calendar."""
    start, end = requested_window(ticket)
    return start is not None and end is not None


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


_FILLER = {"the", "for", "and", "an", "of", "to", "in", "at", "on"}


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
    for key in VENUE_KEYS:
        if isinstance(answers.get(key), str):
            candidates.append(_words(answers[key]))
    resources = list(resources)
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
    if best is not None:
        return best
    # A venue is often named loosely ("Hall for an event" for "Assembly hall"):
    # for those, a shared word is enough to suggest it.
    venue_words = set().union(*[_words(answers[key]) for key in VENUE_KEYS if isinstance(answers.get(key), str)])
    most = 0
    for resource in resources:
        if not resource.is_bookable:
            continue
        shared = len((_words(resource.name) - _FILLER) & (venue_words - _FILLER))
        if shared > most:
            best, most = resource, shared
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


def department_buffers(department_id):
    """The setup time a department keeps around its bookings, before and after."""
    rule = SchedulingRule.objects.filter(department_id=department_id).first()
    if rule is None:
        return DEFAULT_BUFFER, DEFAULT_BUFFER
    return rule.buffer_before_minutes, rule.buffer_after_minutes


def effective_buffers(resource):
    """``(before, after)`` minutes kept clear around a booking of this resource.

    Only a venue or a team has them: stock lent by the piece does not. A value
    set on the resource wins; otherwise the department's rule applies.
    """
    if not resource.is_bookable:
        return 0, 0
    default_before, default_after = department_buffers(resource.department_id)
    before = resource.buffer_before_minutes
    after = resource.buffer_after_minutes
    return (
        default_before if before is None else before,
        default_after if after is None else after,
    )


def windows_clash(first, second):
    """Do two bookings, each ``(start, end, before, after)``, get in each other's way?

    They need a gap between them at least as long as the larger of the earlier
    one's "after" and the later one's "before". The two buffers are not added,
    so a booking never blocks more time than it needs.
    """
    a_start, a_end, a_before, a_after = first
    b_start, b_end, b_before, b_after = second
    a_end = a_end or _FAR_FUTURE
    b_end = b_end or _FAR_FUTURE
    after_a = timedelta(minutes=max(a_after, b_before))
    after_b = timedelta(minutes=max(b_after, a_before))
    return a_start < b_end + after_b and b_start < a_end + after_a


def clashing_allocations(resource, start, end, exclude=None):
    """Bookings of a venue that clash with ``[start, end)`` plus its setup time."""
    before, after = effective_buffers(resource)
    mine = (start, end, before, after)
    allocations = ResourceAllocation.objects.filter(
        resource=resource, status__in=HOLDING
    ).select_related("service_request")
    if exclude is not None:
        allocations = allocations.exclude(pk=exclude)
    return [
        allocation
        for allocation in allocations
        if windows_clash(
            mine,
            (
                allocation.starts_at,
                allocation.ends_at,
                allocation.buffer_before_minutes,
                allocation.buffer_after_minutes,
            ),
        )
    ]


def clash_summary(allocations):
    """Who holds the time, for a message to the person booking."""
    return [
        {
            "ticket_number": allocation.ticket_number,
            "title": allocation.title
            or (allocation.service_request.title if allocation.service_request else ""),
            "starts_at": allocation.starts_at,
            "ends_at": allocation.ends_at,
        }
        for allocation in allocations
    ]


def free_units(resource, start, end):
    """Units free for the whole of ``[start, end)``: what a request may be given.

    A venue or a team is checked against the bookings that get in its way,
    setup time included. Stock lent by the piece is checked by the peak.
    """
    if resource.is_bookable:
        held = sum(a.quantity for a in clashing_allocations(resource, start, end))
        return max(usable_units(resource) - held, 0)
    return max(usable_units(resource) - peak_holds(resource, start, end), 0)


def needs_stock(ticket, stock):
    """Must approving this request say where it comes from?

    A borrowed item does. So does a venue booking, when the request gave a start
    and an end and a venue on the register looks like the one it means.
    """
    if is_borrowed(ticket):
        return True
    if not has_window(ticket):
        return False
    return suggest_resource(ticket, [item for item in stock if item.is_bookable]) is not None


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
    ).select_related("resource")
    for allocation in allocations:
        # Lent items count from the moment they leave. A reservation, and
        # anything booked by time (a room or bus), counts only inside its window.
        by_time = (
            allocation.status == ResourceAllocation.STATUS_RESERVED
            or allocation.resource.is_bookable
        )
        if by_time:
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


def reserve(
    resource, ticket, user, quantity, start, end, override_reason="", overridden_by=None,
    title="", notes="",
):
    """Set units aside, for an approved request or for a booking made on the calendar."""
    before, after = effective_buffers(resource)
    return ResourceAllocation.objects.create(
        resource=resource,
        service_request=ticket,
        ticket_number=ticket.ticketNumber if ticket else "",
        title=title or ((ticket.title or ticket.category) if ticket else ""),
        notes=notes,
        buffer_before_minutes=before,
        buffer_after_minutes=after,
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
    return return_allocation(
        allocation, user, now, condition, note, source=ticket.ticketNumber
    )


def return_allocation(allocation, user, now, condition="", note="", source=""):
    """Take one allocation back. ``source`` names it in the resource's history."""
    stored = CONDITIONS.get(condition, "")
    resource = Resource.objects.select_for_update().get(pk=allocation.resource_id)
    source = source or f"issue ISS-{allocation.pk:04d}"
    working = max(resource.total_quantity - resource.under_repair_quantity, 0)
    units = min(allocation.quantity, working) if stored in (
        ResourceAllocation.CONDITION_DAMAGED,
        ResourceAllocation.CONDITION_LOST,
    ) else 0

    if stored == ResourceAllocation.CONDITION_DAMAGED and units:
        resource.under_repair_quantity += units
        _note_adjustment(
            resource, user, ResourceAdjustment.KIND_REPAIR_STARTED, units,
            f"Came back damaged from {source}",
        )
    elif stored == ResourceAllocation.CONDITION_LOST and units:
        resource.total_quantity -= units
        _note_adjustment(
            resource, user, ResourceAdjustment.KIND_LOST, units,
            f"Not returned from {source}",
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
def returns_nothing(resource):
    """A room or other venue booked by time: used, not handed back, so no condition is asked.

    A vehicle is booked by time too, but it comes back and may be damaged, so it is asked.
    """
    return bool(resource.is_bookable) and resource.resource_type != "VEHICLE"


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
        "bookable": returns_nothing(allocation.resource),
    }


def request_is_waiting(ticket):
    return lifecycle_stage(ticket) == PENDING
