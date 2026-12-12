"""Work orders: maintenance and facilities work to assign, do and close.

GET   work-orders/                the board: Open, In progress, Completed, with its numbers
POST  work-orders/                raise a work order
GET   work-orders/<id>/           one work order and its history
PATCH work-orders/<id>/           change its details, until it is completed
POST  work-orders/<id>/start/     begin the work
POST  work-orders/<id>/complete/  finish it, saying what was done
GET   work-orders/assignees/      the people it can be assigned to

A work order belongs to one department on one campus and may come from an
incident or a service request. Who sees and changes what is the same as the
register: an administrator sees every department, a department head their own
department on every campus, and a supervisor or officer their own campus and
department.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, OpenApiTypes, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import Campus, Department, UserProfile, WorkOrder, WorkOrderEvent
from ismp.oidc_auth import ISMPBearerRequired
from ismp.resources import CanUseRegister
from ismp.ticket_status import find_ticket

User = get_user_model()

COMPLETED_WINDOW_DAYS = 30
MIN_NOTE_LENGTH = 10
PRIORITY_ORDER = {
    WorkOrder.PRIORITY_URGENT: 0,
    WorkOrder.PRIORITY_HIGH: 1,
    WorkOrder.PRIORITY_NORMAL: 2,
    WorkOrder.PRIORITY_LOW: 3,
}
# The people a work order can be given to.
ASSIGNEE_ROLES = (ROLE_OFFICER, ROLE_SUPERVISOR, ROLE_DEPARTMENT_HEAD)


def _name_of(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    return (
        (profile.full_name if profile is not None else "")
        or user.get_full_name().strip()
        or user.get_username()
    )


def serialize_order(order, today):
    done = order.status == WorkOrder.STATUS_COMPLETED
    return {
        "id": order.pk,
        "code": order.code,
        "title": order.title,
        "description": order.description,
        "department_id": order.department_id,
        "department": order.department.name,
        "campus_id": order.campus_id,
        "campus": order.campus.name,
        "location": order.location,
        "priority": order.priority,
        "priority_label": order.get_priority_display(),
        "status": order.status,
        "status_label": order.get_status_display(),
        "assignee_id": order.assigned_to_id,
        "assignee": order.assignee_name or _name_of(order.assigned_to),
        "due_date": order.due_date,
        "overdue": bool(order.due_date and order.due_date < today and not done),
        "ticket_number": order.ticket_number,
        "created_at": order.created_at,
        "created_by": _name_of(order.created_by),
        "started_at": order.started_at,
        "completed_at": order.completed_at,
        "completed_by": _name_of(order.completed_by),
        "completion_note": order.completion_note,
    }


def serialize_event(event):
    return {
        "id": event.pk,
        "kind": event.kind,
        "label": event.get_kind_display(),
        "note": event.note,
        "actor": event.actor_name,
        "created_at": event.created_at,
    }


def _record(order, user, kind, note=""):
    return WorkOrderEvent.objects.create(
        work_order=order,
        kind=kind,
        note=note,
        actor=user,
        actor_name=_name_of(user)[:150],
    )


def _queryset(scope):
    return WorkOrder.objects.select_related(
        "department", "campus", "assigned_to__profile", "created_by__profile", "completed_by__profile"
    ).filter(**scope)


def _within_scope(profile, department_id, campus_id):
    """May this person raise a work order in this department and campus?"""
    if access.placements_enabled():
        scope = access.scope_or_none(profile.user)
        return bool(
            scope is not None
            and scope.allow(department_id=department_id, campus_id=campus_id)
        )
    if profile.role == ROLE_ADMINISTRATOR:
        return True
    if profile.role == ROLE_DEPARTMENT_HEAD:
        return department_id == profile.department_id
    return department_id == profile.department_id and campus_id == profile.campus_id


def _sorted(orders):
    return sorted(
        orders,
        key=lambda order: (
            PRIORITY_ORDER[order.priority],
            order.due_date is None,
            order.due_date or timezone.localdate(),
            order.created_at,
        ),
    )


# --- Input ------------------------------------------------------------------


class WorkOrderSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    description = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    department = serializers.PrimaryKeyRelatedField(queryset=Department.objects.all())
    campus = serializers.PrimaryKeyRelatedField(queryset=Campus.objects.all())
    location = serializers.CharField(required=False, allow_blank=True, max_length=150)
    priority = serializers.ChoiceField(choices=WorkOrder.PRIORITY_CHOICES, required=False, default=WorkOrder.PRIORITY_NORMAL)
    assigned_to = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), required=False, allow_null=True
    )
    assignee_name = serializers.CharField(required=False, allow_blank=True, max_length=150)
    due_date = serializers.DateField(required=False, allow_null=True)
    ticket_number = serializers.CharField(required=False, allow_blank=True, max_length=50)

    def validate_title(self, value):
        title = value.strip()
        if not title:
            raise serializers.ValidationError("Say what the work is.")
        return title


class WorkOrderEditSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200, required=False)
    description = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    location = serializers.CharField(required=False, allow_blank=True, max_length=150)
    priority = serializers.ChoiceField(choices=WorkOrder.PRIORITY_CHOICES, required=False)
    assigned_to = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), required=False, allow_null=True
    )
    assignee_name = serializers.CharField(required=False, allow_blank=True, max_length=150)
    due_date = serializers.DateField(required=False, allow_null=True)

    def validate_title(self, value):
        title = value.strip()
        if not title:
            raise serializers.ValidationError("Say what the work is.")
        return title


class StartSerializer(serializers.Serializer):
    assigned_to = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), required=False, allow_null=True
    )
    assignee_name = serializers.CharField(required=False, allow_blank=True, max_length=150)


class CompleteSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=2000)

    def validate_note(self, value):
        note = value.strip()
        if len(note) < MIN_NOTE_LENGTH:
            raise serializers.ValidationError(
                f"Say what was done (at least {MIN_NOTE_LENGTH} characters)."
            )
        return note


def _check_assignee(user, department_id, campus_id):
    """A work order is given to someone who works in its department."""
    if user is None:
        return
    if access.placements_enabled():
        covered = any(
            placement.covers(
                campus_id=campus_id, department_id=department_id, school_id=None
            )
            for placement in access.live_placements(user)
        )
        if not covered:
            raise ValidationError(
                {"assigned_to": ["Choose someone who works in this department."]}
            )
        return
    profile = getattr(user, "profile", None)
    if profile is None or profile.role not in ASSIGNEE_ROLES or profile.department_id != department_id:
        raise ValidationError({"assigned_to": ["Choose someone who works in this department."]})
    if profile.role != ROLE_DEPARTMENT_HEAD and profile.campus_id != campus_id:
        raise ValidationError({"assigned_to": ["Choose someone who works on this campus."]})


# --- The board --------------------------------------------------------------


class WorkOrderListView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="The work order board",
        parameters=[
            OpenApiParameter("campus", OpenApiTypes.INT, required=False),
            OpenApiParameter("department", OpenApiTypes.INT, required=False),
            OpenApiParameter("priority", OpenApiTypes.STR, required=False),
            OpenApiParameter("search", OpenApiTypes.STR, required=False),
            OpenApiParameter("mine", OpenApiTypes.BOOL, required=False),
            OpenApiParameter("completed", OpenApiTypes.STR, required=False),
            OpenApiParameter("ticket", OpenApiTypes.STR, required=False),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        profile, scope = get_queue_scope(request.user)
        params = request.query_params
        orders = _queryset(scope)
        for key, field in (("campus", "campus_id"), ("department", "department_id")):
            raw = (params.get(key) or "").strip()
            if raw:
                if not raw.isdigit():
                    raise ValidationError({key: [f"Use the number of the {key}."]})
                orders = orders.filter(**{field: int(raw)})

        priority = (params.get("priority") or "").strip().upper()
        if priority:
            if priority not in PRIORITY_ORDER:
                raise ValidationError({"priority": ["That is not a priority."]})
            orders = orders.filter(priority=priority)
        ticket = (params.get("ticket") or "").strip()
        if ticket:
            orders = orders.filter(ticket_number__iexact=ticket)
        if (params.get("mine") or "").lower() == "true":
            orders = orders.filter(assigned_to=request.user)
        search = (params.get("search") or "").strip()
        if search:
            query = (
                Q(title__icontains=search)
                | Q(location__icontains=search)
                | Q(assignee_name__icontains=search)
                | Q(ticket_number__icontains=search)
            )
            digits = search.upper().removeprefix("WO-")
            if digits.isdigit():
                query |= Q(pk=int(digits))
            orders = orders.filter(query)

        # Finished work stays on the board for a while, then drops off it.
        window = (params.get("completed") or ("all" if ticket else str(COMPLETED_WINDOW_DAYS))).strip()
        if window != "all":
            if not window.isdigit():
                raise ValidationError({"completed": ["Use a number of days, or all."]})
            since = timezone.now() - timedelta(days=int(window))
            orders = orders.filter(~Q(status=WorkOrder.STATUS_COMPLETED) | Q(completed_at__gte=since))

        today = timezone.localdate()
        rows = [serialize_order(order, today) for order in _sorted(list(orders))]
        by_status = {key: [] for key, _ in WorkOrder.STATUS_CHOICES}
        for row in rows:
            by_status[row["status"]].append(row)
        urgent = [
            row
            for row in rows
            if row["priority"] in (WorkOrder.PRIORITY_URGENT, WorkOrder.PRIORITY_HIGH)
            and row["status"] != WorkOrder.STATUS_COMPLETED
        ]
        return Response(
            {
                "summary": {
                    "open": len(by_status[WorkOrder.STATUS_OPEN]),
                    "in_progress": len(by_status[WorkOrder.STATUS_IN_PROGRESS]),
                    "completed": len(by_status[WorkOrder.STATUS_COMPLETED]),
                    "urgent": len(urgent),
                    "overdue": sum(1 for row in rows if row["overdue"]),
                },
                "scope": {"role": role_for(request.user) or profile.role, "can_create": True},
                "results": rows,
            }
        )

    @extend_schema(
        tags=["Resources"],
        summary="Raise a work order",
        request=WorkOrderSerializer,
        responses={201: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        profile, scope = get_queue_scope(request.user)
        serializer = WorkOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        department, campus = data["department"], data["campus"]
        if not _within_scope(profile, department.pk, campus.pk):
            raise PermissionDenied(
                "You can only raise work orders for your own department"
                + ("." if role_for(request.user) == ROLE_DEPARTMENT_HEAD else " and campus.")
            )
        due = data.get("due_date")
        if due is not None and due < timezone.localdate():
            raise ValidationError({"due_date": ["Choose a due date from today on."]})
        _check_assignee(data.get("assigned_to"), department.pk, campus.pk)

        number = (data.get("ticket_number") or "").strip()
        if number and find_ticket(number, scope) is None:
            raise ValidationError({"ticket_number": ["That ticket is not in your queue."]})

        assignee = data.get("assigned_to")
        with transaction.atomic():
            order = WorkOrder.objects.create(
                title=data["title"],
                description=(data.get("description") or "").strip(),
                department=department,
                campus=campus,
                location=(data.get("location") or "").strip(),
                priority=data.get("priority", WorkOrder.PRIORITY_NORMAL),
                assigned_to=assignee,
                assignee_name=_name_of(assignee) if assignee else (data.get("assignee_name") or "").strip(),
                due_date=due,
                ticket_number=number,
                created_by=request.user,
            )
            _record(order, request.user, WorkOrderEvent.KIND_CREATED)
            if order.assignee_name:
                _record(order, request.user, WorkOrderEvent.KIND_ASSIGNED, f"Assigned to {order.assignee_name}.")
        order = _queryset({}).get(pk=order.pk)
        return Response(serialize_order(order, timezone.localdate()), status=status.HTTP_201_CREATED)


class WorkOrderDetailView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    def _get(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        return profile, scope, get_object_or_404(_queryset(scope), pk=pk)

    @extend_schema(tags=["Resources"], summary="One work order and its history", responses=OpenApiTypes.OBJECT)
    def get(self, request, pk):
        _, _, order = self._get(request, pk)
        row = serialize_order(order, timezone.localdate())
        row["history"] = [serialize_event(event) for event in order.events.all()]
        return Response(row)

    @extend_schema(
        tags=["Resources"], summary="Change a work order", request=WorkOrderEditSerializer, responses=OpenApiTypes.OBJECT
    )
    def patch(self, request, pk):
        _, _, order = self._get(request, pk)
        if order.status == WorkOrder.STATUS_COMPLETED:
            raise ValidationError({"detail": ["A completed work order can no longer be changed."]})
        serializer = WorkOrderEditSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "due_date" in data and data["due_date"] and data["due_date"] < timezone.localdate() and data["due_date"] != order.due_date:
            raise ValidationError({"due_date": ["Choose a due date from today on."]})
        if "assigned_to" in data:
            _check_assignee(data["assigned_to"], order.department_id, order.campus_id)

        changed = []
        with transaction.atomic():
            order = WorkOrder.objects.select_for_update().get(pk=order.pk)
            for field in ("title", "description", "location", "priority", "due_date"):
                if field in data:
                    value = data[field].strip() if isinstance(data[field], str) else data[field]
                    if getattr(order, field) != value:
                        setattr(order, field, value)
                        changed.append(field.replace("_", " "))
            if "assigned_to" in data or "assignee_name" in data:
                person = data.get("assigned_to", order.assigned_to)
                name = _name_of(person) if person else (data.get("assignee_name") or "").strip()
                if (person != order.assigned_to) or (name != order.assignee_name):
                    order.assigned_to = person
                    order.assignee_name = name
                    changed.append("assignee")
            if changed:
                order.save()
                _record(order, request.user, WorkOrderEvent.KIND_EDITED, "Changed: " + ", ".join(changed))
        order = _queryset({}).get(pk=order.pk)
        return Response(serialize_order(order, timezone.localdate()))


class WorkOrderStartView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"], summary="Start the work", request=StartSerializer, responses=OpenApiTypes.OBJECT
    )
    def post(self, request, pk):
        _, scope = get_queue_scope(request.user)
        serializer = StartSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with transaction.atomic():
            order = get_object_or_404(_queryset(scope).select_for_update(of=("self",)), pk=pk)
            if order.status != WorkOrder.STATUS_OPEN:
                raise ValidationError(
                    {"detail": ["This work has already started." if order.status == WorkOrder.STATUS_IN_PROGRESS else "This work is already completed."]}
                )
            person = data.get("assigned_to") or order.assigned_to
            _check_assignee(person, order.department_id, order.campus_id)
            name = (
                _name_of(person)
                if person
                else (data.get("assignee_name") or order.assignee_name or "").strip()
            )
            # Starting work on something nobody has been given takes it on.
            if not person and not name:
                person = request.user
                name = _name_of(request.user)
            now = timezone.now()
            order.assigned_to = person
            order.assignee_name = name
            order.status = WorkOrder.STATUS_IN_PROGRESS
            order.started_at = now
            order.save()
            _record(order, request.user, WorkOrderEvent.KIND_STARTED, f"Started by {name}." if name else "")
        order = _queryset({}).get(pk=order.pk)
        return Response(serialize_order(order, timezone.localdate()))


class WorkOrderCompleteView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"], summary="Finish the work", request=CompleteSerializer, responses=OpenApiTypes.OBJECT
    )
    def post(self, request, pk):
        _, scope = get_queue_scope(request.user)
        serializer = CompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        note = serializer.validated_data["note"]
        with transaction.atomic():
            order = get_object_or_404(_queryset(scope).select_for_update(of=("self",)), pk=pk)
            if order.status == WorkOrder.STATUS_COMPLETED:
                raise ValidationError({"detail": ["This work is already completed."]})
            if order.status == WorkOrder.STATUS_OPEN:
                raise ValidationError({"detail": ["Start the work first."]})
            order.status = WorkOrder.STATUS_COMPLETED
            order.completed_at = timezone.now()
            order.completed_by = request.user
            order.completion_note = note
            order.save()
            _record(order, request.user, WorkOrderEvent.KIND_COMPLETED, note)
        order = _queryset({}).get(pk=order.pk)
        return Response(serialize_order(order, timezone.localdate()))


class AssigneeListView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="The people a work order can be given to",
        parameters=[
            OpenApiParameter("department", OpenApiTypes.INT, required=True),
            OpenApiParameter("campus", OpenApiTypes.INT, required=True),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        profile, _ = get_queue_scope(request.user)
        try:
            department_id = int(request.query_params.get("department", ""))
            campus_id = int(request.query_params.get("campus", ""))
        except ValueError as error:
            raise ValidationError({"department": ["Give the department and campus."]}) from error
        if not _within_scope(profile, department_id, campus_id):
            return Response({"results": []})
        people = UserProfile.objects.select_related("user").filter(
            department_id=department_id, role__in=ASSIGNEE_ROLES
        ).filter(Q(campus_id=campus_id) | Q(role=ROLE_DEPARTMENT_HEAD))
        return Response(
            {
                "results": sorted(
                    (
                        {"id": person.user_id, "name": person.full_name or person.user.get_username(), "role": person.role}
                        for person in people
                    ),
                    key=lambda item: item["name"].lower(),
                )
            }
        )
