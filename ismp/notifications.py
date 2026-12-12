"""Which notifications an account may see while acting in one place.

A notification is a small thing that names a big one: "SLA breached --
INC-2026-0142". The link is the leak. Under the old single-role model that
could not go wrong, because a person only ever had one place to be. With
placements, somebody who has switched to North Campus can still hold a
notification that was created an hour ago while they were working Main Campus,
and the ticket number in it is a ticket they can no longer open.

So the rule is:

* a notification with no ticket number (a reminder, an announcement) is that
  person's own business and is shown;
* a notification about a ticket **they raised** is always shown -- requesters
  see the status of their own request whatever else they are doing that day;
* a notification about any other ticket is shown only when the ticket falls
  inside the scope they are currently acting in.

When there is no live context there is no scope to test against, and the answer
is no: an unanswerable question defaults to not shown, never to shown. The
notifications are not deleted, only withheld, so choosing a role brings them
straight back.

While ``ISMP_PLACEMENTS_ENABLED`` is off this module returns the query
untouched -- the deployment behaves exactly as it did before.
"""

from django.db.models import Q

from ismp import access
from ismp.models import Incident, ServiceRequest

# The two ticket tables name their number differently, and a field that does
# not exist is an error rather than an empty answer, so the pair is stated once.
NUMBER_FIELDS = ((Incident, "ticket_number"), (ServiceRequest, "ticketNumber"))


def raised_by(user, numbers):
    """The ticket numbers among ``numbers`` that this account raised itself."""

    if not numbers:
        return set()
    owned = set()
    for model, field in NUMBER_FIELDS:
        owned |= set(
            model.objects.filter(requester_id=user.pk, **{f"{field}__in": numbers})
            .values_list(field, flat=True)
        )
    return owned


def reachable(user, numbers, *, scope):
    """The ticket numbers among ``numbers`` the acting scope can still open."""

    if not numbers or scope is None:
        return set()
    condition = scope.ticket_q()
    found = set()
    for model, field in NUMBER_FIELDS:
        found |= set(
            model.objects.filter(condition, **{f"{field}__in": numbers}).values_list(
                field, flat=True
            )
        )
    return found


def visible_queryset(user, queryset):
    """Narrow a notification queryset to what the acting context may show."""

    if not access.placements_enabled():
        return queryset

    numbers = set(
        queryset.exclude(ticket_number="")
        .exclude(ticket_number__isnull=True)
        .values_list("ticket_number", flat=True)
    )
    if not numbers:
        return queryset

    allowed = raised_by(user, numbers) | reachable(
        user, numbers, scope=access.scope_or_none(user)
    )
    return queryset.filter(Q(ticket_number="") | Q(ticket_number__in=allowed))
