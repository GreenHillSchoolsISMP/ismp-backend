"""Reports and analytics: how a department's service operation performed in a month.

GET reports/operations/?month=YYYY-MM   the four headline numbers, six months of
                                        request volume, requests by campus, how each
                                        service category did, and what needs
                                        management attention right now

Who sees it: a supervisor (their campus and department), a department head (their
department on every campus) and an administrator (everything, any department).
Officers do not. The numbers are counted here, so a page and an export always agree.

What the words mean (the page prints the same definitions):

* Submitted: a service request made in the month, not deleted.
* Fulfilled: completed (resolved or closed) and not declined.
* Declined: turned down by an officer. It is a decision, not a failure to deliver,
  so it is left out of the fulfilment rate.
* Fulfilment rate: of the requests made in the month that have reached their needed-by
  date or been completed, the share completed by the date the requester needed them
  (a request with no date is on time once it is completed).
* Response: from submission to the first action on it (accepted, approved or declined).
* Asset utilisation: unit-hours held (reserved or on loan) divided by unit-hours
  registered, over the month so far.
"""

from collections import Counter
from datetime import datetime, timedelta

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.issuance import STATUS_OVERDUE, issue_status
from ismp.models import Resource, ResourceAllocation, ServiceRequest, WorkOrder
from ismp.oidc_auth import ISMPBearerRequired
from ismp.overview import DONE_STATUSES, OverviewView, _awaiting, _scope

REPORT_ROLES = {ROLE_SUPERVISOR, ROLE_DEPARTMENT_HEAD, ROLE_ADMINISTRATOR}
MONTHS_SHOWN = 6
MONTH_CHOICES = 12
CATEGORY_ROWS = 6
OTHER_SERVICES = "Other services"


class CanViewReports(BasePermission):
    message = "Only a supervisor, department head or administrator can open reports."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        return scope is not None and role_for(request.user) in REPORT_ROLES


def _month_start(day):
    return timezone.make_aware(datetime.combine(day.replace(day=1), datetime.min.time()))


def _next_month(day):
    first = day.replace(day=1)
    return (first + timedelta(days=32)).replace(day=1)


def _add_months(day, months):
    year, index = divmod(day.year * 12 + day.month - 1 + months, 12)
    return day.replace(year=year, month=index + 1, day=1)


def _parse_month(raw, today):
    """The first day of the month asked for. It must be one of the months offered."""
    this_month = today.replace(day=1)
    if not raw:
        return this_month
    try:
        picked = datetime.strptime(raw, "%Y-%m").date()
    except ValueError as error:
        raise ValidationError({"month": ["Use a month such as 2026-11."]}) from error
    oldest = _add_months(this_month, -(MONTH_CHOICES - 1))
    if picked > this_month or picked < oldest:
        raise ValidationError({"month": ["Choose one of the months offered."]})
    return picked


def _completed_at(ticket):
    return ticket.resolved_at or ticket.closed_at


def _is_fulfilled(status, declined_at):
    return status in DONE_STATUSES and declined_at is None


def _fulfilment(rows, now):
    """``(on_time, due)`` for requests made in the month, and the rate they give."""
    on_time = due = 0
    for status, declined_at, required_by, resolved_at, closed_at in rows:
        if declined_at is not None:
            continue
        if status in DONE_STATUSES:
            due += 1
            finished = resolved_at or closed_at
            if required_by is None or finished is None or finished <= required_by:
                on_time += 1
        elif required_by is not None and required_by < now:
            due += 1
    return on_time, due


def _first_action_hours(rows):
    hours = []
    for created, accepted, approved, declined in rows:
        moments = [moment for moment in (accepted, approved, declined) if moment is not None]
        if moments:
            hours.append(max((min(moments) - created).total_seconds(), 0) / 3600)
    return (sum(hours) / len(hours) if hours else None), len(hours)


def _utilisation(resources, window_start, window_end):
    """Unit-hours held over unit-hours registered, between two moments."""
    seconds = (window_end - window_start).total_seconds()
    units = sum(item.total_quantity for item in resources)
    if seconds <= 0 or units <= 0:
        return None
    held = 0.0
    allocations = ResourceAllocation.objects.filter(
        resource__in=resources,
        status__in=[
            ResourceAllocation.STATUS_RESERVED,
            ResourceAllocation.STATUS_ISSUED,
            ResourceAllocation.STATUS_RETURNED,
        ],
        starts_at__lt=window_end,
    )
    for allocation in allocations:
        begins = allocation.starts_at
        if allocation.status == ResourceAllocation.STATUS_RETURNED:
            ends = allocation.returned_at or allocation.ends_at or window_start
        elif allocation.status == ResourceAllocation.STATUS_ISSUED:
            ends = window_end
        else:
            ends = allocation.ends_at or window_end
        overlap = (min(ends, window_end) - max(begins, window_start)).total_seconds()
        if overlap > 0:
            held += overlap * allocation.quantity
    return min(round(held / (units * seconds) * 100), 100)


class OperationsReportView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewReports]

    @extend_schema(
        tags=["Overview"],
        summary="The operations report for one month",
        parameters=[
            OpenApiParameter("month", OpenApiTypes.STR, required=False),
            OpenApiParameter("department", OpenApiTypes.INT, required=False),
            OpenApiParameter("campus", OpenApiTypes.INT, required=False),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        profile, scope, picks_department, picks_campus = _scope(request)
        now = timezone.now()
        today = timezone.localdate()
        first = _parse_month(request.query_params.get("month"), today)
        start = _month_start(first)
        end = _month_start(_next_month(first))
        window_end = min(end, now)

        requests = ServiceRequest.objects.filter(
            ticket_type="SERVICE", deleted_at__isnull=True, **scope
        )
        in_month = requests.filter(createdAt__gte=start, createdAt__lt=end)
        resources = list(Resource.objects.filter(is_active=True, **scope))

        on_time, due = _fulfilment(
            in_month.values_list("status", "declined_at", "required_by", "resolved_at", "closed_at"),
            now,
        )
        average_hours, answered = _first_action_hours(
            in_month.values_list("createdAt", "accepted_at", "approved_at", "declined_at")
        )

        months = [_add_months(first, offset) for offset in range(-(MONTHS_SHOWN - 1), 1)]
        return Response(
            {
                "scope": OverviewView._scope_block(profile, scope, picks_department, picks_campus),
                "period": {
                    "month": first.strftime("%Y-%m"),
                    "label": first.strftime("%B %Y"),
                    "is_current": first == today.replace(day=1),
                    "options": [
                        {"value": option.strftime("%Y-%m"), "label": option.strftime("%B %Y")}
                        for option in (
                            _add_months(today.replace(day=1), -offset) for offset in range(MONTH_CHOICES)
                        )
                    ],
                },
                "cards": {
                    "received": in_month.count(),
                    "fulfilment": {
                        "rate": round(on_time / due * 100) if due else None,
                        "on_time": on_time,
                        "due": due,
                    },
                    "response": {"average_hours": average_hours, "answered": answered},
                    "utilisation": {"percent": _utilisation(resources, start, window_end)},
                },
                "volume": self._volume(requests, months, first),
                "campuses": self._campuses(in_month),
                "categories": self._categories(in_month),
                "controls": self._controls(requests, scope, resources, now, today),
            }
        )

    # ------------------------------------------------------------------ pieces

    @staticmethod
    def _volume(requests, months, selected):
        since = _month_start(months[0])
        counts = Counter()
        for created in requests.filter(createdAt__gte=since).values_list("createdAt", flat=True):
            local = timezone.localtime(created)
            counts[(local.year, local.month)] += 1
        return {
            "year": selected.year,
            "months": [
                {
                    "month": month.strftime("%Y-%m"),
                    "label": month.strftime("%b"),
                    "count": counts[(month.year, month.month)],
                    "selected": month == selected,
                }
                for month in months
            ],
        }

    @staticmethod
    def _campuses(in_month):
        counts = Counter()
        for name in in_month.values_list("campus__name", flat=True):
            counts[name or "No campus"] += 1
        total = sum(counts.values())
        return [
            {"campus": name, "count": count, "percent": round(count / total * 100) if total else 0}
            for name, count in counts.most_common()
        ]

    @staticmethod
    def _categories(in_month):
        requests = Counter()
        fulfilled = Counter()
        for category, status, declined_at in in_month.values_list("category", "status", "declined_at"):
            label = (category or "").strip() or OTHER_SERVICES
            requests[label] += 1
            if _is_fulfilled(status, declined_at):
                fulfilled[label] += 1
        ranked = [label for label, _ in requests.most_common() if label != OTHER_SERVICES]
        shown, rest = ranked[:CATEGORY_ROWS], ranked[CATEGORY_ROWS:]
        rows = [(label, requests[label], fulfilled[label]) for label in shown]
        other_requests = requests.get(OTHER_SERVICES, 0) + sum(requests[label] for label in rest)
        other_fulfilled = fulfilled.get(OTHER_SERVICES, 0) + sum(fulfilled[label] for label in rest)
        if other_requests:
            rows.append((OTHER_SERVICES, other_requests, other_fulfilled))
        return [
            {
                "category": label,
                "requests": count,
                "fulfilled": done,
                "rate": round(done / count * 100) if count else 0,
            }
            for label, count, done in rows
        ]

    @staticmethod
    def _controls(requests, scope, resources, now, today):
        """What needs management attention right now, whatever month is shown."""
        overdue_orders = (
            WorkOrder.objects.filter(due_date__lt=today, **scope)
            .exclude(status=WorkOrder.STATUS_COMPLETED)
            .count()
        )
        awaiting = _awaiting(requests).count()
        in_repair = sum(item.under_repair_quantity for item in resources)
        stock = [item for item in resources if not item.is_bookable]
        overdue_loans = sum(
            1
            for loan in ResourceAllocation.objects.select_related("service_request").filter(
                resource__in=stock, status=ResourceAllocation.STATUS_ISSUED
            )
            if issue_status(loan, today) == STATUS_OVERDUE
        )
        no_custodian = sum(1 for item in resources if item.custodian_id is None)
        return [
            {"key": "overdue_work_orders", "label": "Overdue work orders", "count": overdue_orders, "tone": "red", "link": "/work-orders"},
            {"key": "awaiting_approval", "label": "Requests awaiting approval", "count": awaiting, "tone": "amber", "link": "/officer/service-requests"},
            {"key": "in_repair", "label": "Assets marked for repair", "count": in_repair, "tone": "blue", "link": "/resources"},
            {"key": "overdue_loans", "label": "Overdue shared items", "count": overdue_loans, "tone": "red", "link": "/issuance"},
            {"key": "no_custodian", "label": "Resource records without custodian", "count": no_custodian, "tone": "amber", "link": "/resources"},
        ]
