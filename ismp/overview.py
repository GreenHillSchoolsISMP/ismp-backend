"""The overview: the numbers an officer or a head starts the day with.

GET overview/   the cards, the activity chart, the request mix, the requests
                that need action, the next bookings and the alerts, in one answer

It is worked out on the server, for one department, so the page only draws it.
Who sees what is the same as every other workspace page: an administrator sees
every department and may pick one, a department head sees their own department
on every campus and may pick a campus, and a supervisor or officer sees their own
campus and department.
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta

from django.db.models import F, Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.campus_queue import ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD, get_queue_scope
from ismp.issuance import STATUS_DUE_TODAY, STATUS_OVERDUE, issue_status
from ismp.models import Campus, Department, Resource, ResourceAllocation, ServiceRequest, WorkOrder
from ismp.oidc_auth import ISMPBearerRequired
from ismp.request_stage import lifecycle_stage
from ismp.resource_allocation import HOLDING, held_now, usable_units
from ismp.resources import CanUseRegister

ACTIVITY_PERIODS = (7, 30)
SOON_HOURS = 48
ATTENTION_ROWS = 5
BOOKING_ROWS = 5
MIX_SLICES = 5
ALERTS_PER_KIND = 2
CAPACITY_WATCH = 0.9
DONE_STATUSES = ("RESOLVED", "CLOSED")


def _number(params, key):
    raw = (params.get(key) or "").strip()
    if not raw:
        return None
    if not raw.isdigit():
        raise ValidationError({key: [f"Use the number of the {key}."]})
    return int(raw)


def _scope(request):
    """The profile, the filters its role is held to, and what it may narrow.

    ``department`` and ``campus`` are query parameters, so they are a request to
    *narrow*, never to widen: each is applied on top of the role's own filters.
    Who may narrow by what comes from the role the account is acting as, not
    from ``UserProfile.role``, because with placements enabled the profile only
    records the strongest role somebody holds and says nothing about the one
    they are currently in.
    """

    profile, base = get_queue_scope(request.user)
    scope = dict(base)

    if access.placements_enabled():
        # The scope already knows exactly which places it covers, so the
        # parameters are filtered through it rather than trusted. A stale
        # bookmark that names another campus is ignored, which shows the person
        # their own scope -- never somebody else's.
        acting_scope = access.scope_for_user(request.user)
        picks_department = acting_scope.is_organisation
        picks_campus = acting_scope.is_organisation
        department = _number(request.query_params, "department")
        if department and acting_scope.allow(department_id=department):
            scope["department_id"] = department
        campus = _number(request.query_params, "campus")
        if campus and acting_scope.allow(campus_id=campus):
            scope["campus_id"] = campus
        return profile, scope, picks_department, picks_campus

    role = profile.role
    picks_department = role == ROLE_ADMINISTRATOR
    picks_campus = role in (ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD)
    if picks_department:
        department = _number(request.query_params, "department")
        if department:
            scope["department_id"] = department
    if picks_campus:
        campus = _number(request.query_params, "campus")
        if campus:
            scope["campus_id"] = campus
    return profile, scope, picks_department, picks_campus


def _day(moment):
    return timezone.localtime(moment).date()


def _start_of(day):
    return timezone.make_aware(datetime.combine(day, datetime.min.time()))


def _awaiting(requests):
    """Service requests nobody has decided yet: not approved, declined or done."""
    return requests.filter(declined_at__isnull=True, approved_at__isnull=True).exclude(
        status__in=DONE_STATUSES
    )


def _needed(ticket, now):
    """How pressing the date the requester gave is: overdue, soon, later or none."""
    if ticket.required_by is None:
        return "none"
    if ticket.required_by <= now:
        return "overdue"
    if ticket.required_by <= now + timedelta(hours=SOON_HOURS):
        return "soon"
    return "later"


def _requester_department(ticket):
    profile = getattr(ticket.requester, "profile", None) if ticket.requester_id else None
    if profile is not None and profile.department_id:
        return profile.department.name
    return ""


class OverviewView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Overview"],
        summary="The overview of a department's service operation",
        parameters=[
            OpenApiParameter("department", OpenApiTypes.INT, required=False),
            OpenApiParameter("campus", OpenApiTypes.INT, required=False),
            OpenApiParameter("days", OpenApiTypes.INT, required=False),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        profile, scope, picks_department, picks_campus = _scope(request)
        days = _number(request.query_params, "days") or ACTIVITY_PERIODS[0]
        if days not in ACTIVITY_PERIODS:
            raise ValidationError({"days": ["Choose 7 or 30 days."]})

        now = timezone.now()
        today = timezone.localdate()

        requests = ServiceRequest.objects.filter(
            ticket_type="SERVICE", deleted_at__isnull=True, **scope
        )
        orders = WorkOrder.objects.filter(**scope)
        resources = Resource.objects.select_related("campus", "department").filter(
            is_active=True, **scope
        )
        resource_list = list(resources)
        stock = [item for item in resource_list if not item.is_bookable]
        venues = [item for item in resource_list if item.is_bookable]

        awaiting = _awaiting(requests)
        awaiting_count = awaiting.count()
        soon_count = awaiting.filter(required_by__lte=now + timedelta(hours=SOON_HOURS)).count()

        unfinished = orders.exclude(status=WorkOrder.STATUS_COMPLETED)
        unfinished_count = unfinished.count()
        by_tomorrow = unfinished.filter(
            due_date__gte=today, due_date__lte=today + timedelta(days=1)
        ).count()
        overdue_orders = list(
            unfinished.filter(due_date__lt=today)
            .select_related("campus")
            .order_by("due_date", "id")
        )

        held = held_now([item.pk for item in resource_list])
        total_units = sum(item.total_quantity for item in resource_list)
        allocated_units = sum(min(held.get(item.pk, 0), item.total_quantity) for item in resource_list)
        utilisation = round(allocated_units / total_units * 100) if total_units else None

        loans = list(
            ResourceAllocation.objects.select_related("resource__campus", "service_request")
            .filter(resource__in=stock, status=ResourceAllocation.STATUS_ISSUED)
            .order_by("ends_at", "id")
        )
        overdue_loans = [loan for loan in loans if issue_status(loan, today) == STATUS_OVERDUE]
        due_today = [loan for loan in loans if issue_status(loan, today) == STATUS_DUE_TODAY]

        return Response(
            {
                "scope": self._scope_block(profile, scope, picks_department, picks_campus),
                "cards": {
                    "awaiting": {"count": awaiting_count, "soon": soon_count},
                    "work_orders": {
                        "open": unfinished_count,
                        "due_by_tomorrow": by_tomorrow,
                        "overdue": len(overdue_orders),
                    },
                    "utilisation": {
                        "percent": utilisation,
                        "allocated": allocated_units,
                        "total": total_units,
                    },
                    "returns": {
                        "due": len(overdue_loans) + len(due_today),
                        "overdue": len(overdue_loans),
                        "due_today": len(due_today),
                    },
                },
                "activity": self._activity(requests, days, today),
                "mix": self._mix(requests, today),
                "attention": self._attention(awaiting, now),
                "bookings": self._bookings(venues, now),
                "alerts": self._alerts(overdue_loans, overdue_orders, resource_list, held),
                "badges": {"service_requests": awaiting_count, "work_orders": unfinished_count},
            }
        )

    # ------------------------------------------------------------------ pieces

    @staticmethod
    def _scope_block(profile, scope, picks_department, picks_campus):
        department = Department.objects.filter(pk=scope.get("department_id")).first()
        campus = Campus.objects.filter(pk=scope.get("campus_id")).first()
        return {
            "role": profile.role,
            "department_id": department.pk if department else None,
            "department": department.name if department else None,
            "campus_id": campus.pk if campus else None,
            "campus": campus.name if campus else None,
            "can_pick_department": picks_department,
            "can_pick_campus": picks_campus,
        }

    @staticmethod
    def _activity(requests, days, today):
        """Requests received and completed, each counted on the day it happened."""
        first = today - timedelta(days=days - 1)
        since = _start_of(first)
        received = Counter()
        completed = Counter()
        rows = requests.filter(
            Q(createdAt__gte=since) | Q(resolved_at__gte=since) | Q(closed_at__gte=since)
        ).values_list("createdAt", "resolved_at", "closed_at", "status", "declined_at")
        for created, resolved, closed, status, declined in rows:
            if _day(created) >= first:
                received[_day(created)] += 1
            finished = resolved or closed
            if finished and status in DONE_STATUSES and declined is None and _day(finished) >= first:
                completed[_day(finished)] += 1
        points = []
        for offset in range(days):
            day = first + timedelta(days=offset)
            points.append(
                {
                    "date": day.isoformat(),
                    "label": day.strftime("%a") if days <= 7 else f"{day.strftime('%b')} {day.day}",
                    "received": received[day],
                    "completed": completed[day],
                }
            )
        return {"days": days, "points": points}

    @staticmethod
    def _mix(requests, today):
        """This month's requests by service category: the biggest few, then the rest."""
        month_start = _start_of(today.replace(day=1))
        counts = Counter()
        for category in requests.filter(createdAt__gte=month_start).values_list("category", flat=True):
            counts[(category or "").strip() or "Other"] += 1
        total = sum(counts.values())
        ranked = [(label, count) for label, count in counts.most_common() if label != "Other"]
        shown, rest = ranked[:MIX_SLICES], ranked[MIX_SLICES:]
        other = counts.get("Other", 0) + sum(count for _, count in rest)
        items = [{"label": label, "count": count} for label, count in shown]
        if other:
            items.append({"label": "Other", "count": other})
        for item in items:
            item["percent"] = round(item["count"] / total * 100) if total else 0
        return {"total": total, "items": items}

    @staticmethod
    def _attention(awaiting, now):
        """The requests that need a decision, the soonest-needed first."""
        rows = (
            awaiting.select_related("department", "campus", "requester__profile__department")
            .order_by(F("required_by").asc(nulls_last=True), "createdAt", "id")[:ATTENTION_ROWS]
        )
        return [
            {
                "ticket_number": ticket.ticketNumber,
                "title": ticket.title or ticket.category,
                "category": ticket.category,
                "requested_by": ticket.reportedBy,
                "requester_department": _requester_department(ticket),
                "department": ticket.department.name if ticket.department_id else "",
                "campus": ticket.campus.name if ticket.campus_id else "",
                "created_at": ticket.createdAt,
                "required_by": ticket.required_by,
                "needed": _needed(ticket, now),
                "stage": lifecycle_stage(ticket),
            }
            for ticket in rows
        ]

    @staticmethod
    def _bookings(venues, now):
        """The next reservations of the venues and teams in scope."""
        rows = (
            ResourceAllocation.objects.select_related("resource__campus")
            .filter(resource__in=venues, status__in=HOLDING, starts_at__gte=now)
            .order_by("starts_at", "id")[:BOOKING_ROWS]
        )
        return [
            {
                "id": booking.pk,
                "title": booking.title or "Booking",
                "resource": booking.resource.name,
                "campus": booking.resource.campus.name,
                "starts_at": booking.starts_at,
                "ends_at": booking.ends_at,
            }
            for booking in rows
        ]

    @staticmethod
    def _alerts(overdue_loans, overdue_orders, resources, held):
        alerts = []
        for loan in overdue_loans[:ALERTS_PER_KIND]:
            alerts.append(
                {
                    "kind": "overdue_return",
                    "label": f"Overdue return · {loan.resource.name}",
                    "detail": f"{loan.issue_code} · {loan.resource.campus.name}",
                    "link": "/issuance",
                }
            )
        for order in overdue_orders[:ALERTS_PER_KIND]:
            alerts.append(
                {
                    "kind": "overdue_work_order",
                    "label": f"Work order overdue · {order.title}",
                    "detail": f"{order.code} · {order.campus.name}",
                    "link": "/work-orders",
                }
            )
        crowded = defaultdict(float)
        for item in resources:
            usable = usable_units(item)
            if usable and held.get(item.pk, 0) / usable >= CAPACITY_WATCH:
                crowded[item.pk] = held[item.pk] / usable
        for item in sorted(
            (item for item in resources if item.pk in crowded), key=lambda row: -crowded[row.pk]
        )[:ALERTS_PER_KIND]:
            free = max(usable_units(item) - held.get(item.pk, 0), 0)
            alerts.append(
                {
                    "kind": "capacity",
                    "label": f"Capacity watch · {item.name}",
                    "detail": f"Only {free} available across registered units",
                    "link": f"/resources/{item.pk}",
                }
            )
        return alerts
