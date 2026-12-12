"""The resource register: what each department keeps for the school to use.

GET   resources/                 the list, with the totals for the page's cards
POST  resources/                 register a new resource
GET   resources/<id>/            one resource, with its history
PATCH resources/<id>/            change its details (not its counts)
POST  resources/<id>/adjust/     change a count, always with the reason kept
POST  resources/<id>/retire/     retire or restore a resource

Some types carry one identifying detail: a vehicle its number plate, furniture
and equipment a serial number, a venue its seating capacity, and "Other" a
description the person types, with an optional labelled identifier (see
``Resource.IDENTIFIER_FIELDS``). It is optional, and refused for a type that
does not have it.

Who may do what is decided here, from the role on the profile, and the client
can never widen it:

* an Administrator sees and manages every department on every campus,
* a Department Head sees and manages their own department on every campus,
* a Department Supervisor sees and manages their own campus and department,
  but cannot retire a resource,
* an Action Officer sees their own campus and department and can only
  send a unit for repair or take it back,
* every other role is refused.
"""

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
    CanViewCampusQueue,
    get_queue_scope,
)
from ismp.models import (
    Campus,
    Department,
    Resource,
    ResourceAdjustment,
    ResourceAllocation,
)
from ismp.oidc_auth import ISMPBearerRequired
from ismp.resource_allocation import (
    effective_buffers,
    held_now,
    peak_holds,
    pending_units,
)

User = get_user_model()

MANAGE_ROLES = {ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD, ROLE_SUPERVISOR}
RETIRE_ROLES = {ROLE_ADMINISTRATOR, ROLE_DEPARTMENT_HEAD}

MAX_UNITS = 1_000_000
HISTORY_LIMIT = 100
ALLOCATION_LIMIT = 100

# The ways a count can change. The key is what the client sends.
KIND_ADD = "add"
KIND_REMOVE = "remove"
KIND_REPAIR = "repair_started"
KIND_REPAIRED = "repair_done"
KIND_LOST = "lost"
KIND_DISPOSE = "disposed"
KIND_CORRECT = "correct"
ADJUST_KINDS = (
    KIND_ADD,
    KIND_REMOVE,
    KIND_REPAIR,
    KIND_REPAIRED,
    KIND_LOST,
    KIND_DISPOSE,
    KIND_CORRECT,
)
# An officer may only flag a unit for repair or take it back.
OFFICER_KINDS = {KIND_REPAIR, KIND_REPAIRED}
# These always need a reason; for a repair it is optional.
REASON_REQUIRED = {KIND_ADD, KIND_REMOVE, KIND_LOST, KIND_DISPOSE, KIND_CORRECT}

HISTORY_KIND = {
    KIND_ADD: ResourceAdjustment.KIND_ADDED,
    KIND_REMOVE: ResourceAdjustment.KIND_REMOVED,
    KIND_REPAIR: ResourceAdjustment.KIND_REPAIR_STARTED,
    KIND_REPAIRED: ResourceAdjustment.KIND_REPAIR_DONE,
    KIND_LOST: ResourceAdjustment.KIND_LOST,
    KIND_DISPOSE: ResourceAdjustment.KIND_DISPOSED,
    KIND_CORRECT: ResourceAdjustment.KIND_CORRECTED,
}

# How full a resource is: the label beside its bar.
BUSY_FROM = 85


def utilisation_label(allocated, usable):
    if usable <= 0:
        return "No stock"
    if allocated > usable:
        return "Over-allocated"
    if allocated == usable:
        return "Full"
    if allocated * 100 >= BUSY_FROM * usable:
        return "Busy"
    return "Good"


class CanUseRegister(CanViewCampusQueue):
    """The register shares the queue's scope, so it shares the permission."""

    message = "You do not have access to the resource register."


# --- Usage ------------------------------------------------------------------


def usage_for(resource_ids):
    """Units held now and units asked for and waiting, for each resource.

    "Allocated" is what is out on loan or reserved for the present moment.
    "Pending" is what requests still waiting for a decision have asked for.
    """
    ids = list(resource_ids)
    if not ids:
        return {}
    held = held_now(ids)
    waiting = pending_units(Resource.objects.filter(pk__in=ids, is_active=True))
    return {
        pk: {"allocated": held.get(pk, 0), "pending": waiting.get(pk, 0)}
        for pk in ids
    }


# --- Who may do what --------------------------------------------------------
#
# Two authorization worlds, one set of answers. With ISMP_PLACEMENTS_ENABLED
# off, the role and place come from the three profile columns. On, they come
# from the live context, so a Supervisor who is currently acting as an Action
# Officer cannot quietly edit the register: the capability is read from the
# role they chose, and the place from the placements behind it.


def _acting_scope(profile):
    """The scope behind this profile's account, or ``None`` if there is none."""

    if profile is None:
        return None
    return access.scope_or_none(profile.user)


def can_manage(profile, resource):
    """Create, edit and change the counts of this resource."""

    if access.placements_enabled():
        scope = _acting_scope(profile)
        if scope is None or not scope.can(access.CAP_MANAGE_RESOURCES):
            return False
        return scope.allow(
            department_id=resource.department_id,
            campus_id=resource.campus_id,
        )

    if profile.role == ROLE_ADMINISTRATOR:
        return True
    if profile.role == ROLE_DEPARTMENT_HEAD:
        return resource.department_id == profile.department_id
    if profile.role == ROLE_SUPERVISOR:
        return (
            resource.department_id == profile.department_id
            and resource.campus_id == profile.campus_id
        )
    return False


def can_retire(profile, resource):
    if access.placements_enabled():
        scope = _acting_scope(profile)
        if scope is None:
            return False
        # Retiring stock is not a supervisor act, and CAP_MANAGE_RESOURCES does
        # not imply it: a Supervisor adjusts counts but cannot write a resource
        # off the register.
        return scope.role_label in RETIRE_ROLES and can_manage(profile, resource)

    return profile.role in RETIRE_ROLES and can_manage(profile, resource)


def allowed_kinds(profile, resource):
    if access.placements_enabled():
        scope = _acting_scope(profile)
        if scope is None:
            return []
        if can_manage(profile, resource):
            return list(ADJUST_KINDS)
        if scope.can(access.CAP_ADJUST_RESOURCE_COUNTS) and scope.allow(
            department_id=resource.department_id,
            campus_id=resource.campus_id,
        ):
            return sorted(OFFICER_KINDS)
        return []

    if can_manage(profile, resource):
        return list(ADJUST_KINDS)
    if profile.role == ROLE_OFFICER:
        return sorted(OFFICER_KINDS)
    return []


def _within_scope(profile, department_id, campus_id):
    """May this person register a resource in this department and campus?"""

    if access.placements_enabled():
        scope = _acting_scope(profile)
        if scope is None or not scope.can(access.CAP_MANAGE_RESOURCES):
            return False
        return scope.allow(department_id=department_id, campus_id=campus_id)

    if profile.role == ROLE_ADMINISTRATOR:
        return True
    if profile.role == ROLE_DEPARTMENT_HEAD:
        return department_id == profile.department_id
    if profile.role == ROLE_SUPERVISOR:
        return (
            department_id == profile.department_id
            and campus_id == profile.campus_id
        )
    return False


# --- Serializing ------------------------------------------------------------


def _name_of(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    return (
        (profile.full_name if profile is not None else "")
        or user.get_full_name().strip()
        or user.get_username()
    )


def serialize_resource(resource, usage, profile):
    total = resource.total_quantity
    repair = resource.under_repair_quantity
    allocated = usage["allocated"]
    pending = usage["pending"]
    usable = max(total - repair, 0)
    available = max(usable - allocated, 0)
    percent = round(allocated * 100 / usable) if usable > 0 else 0
    return {
        "id": resource.pk,
        "code": resource.code,
        "name": resource.name,
        "resource_type": resource.resource_type,
        "type_label": resource.get_resource_type_display(),
        "department_id": resource.department_id,
        "department": resource.department.name,
        "campus_id": resource.campus_id,
        "campus": resource.campus.name,
        "is_bookable": resource.is_bookable,
        "custodian_id": resource.custodian_id,
        "custodian": _name_of(resource.custodian),
        "storage_location": resource.storage_location,
        "number_plate": resource.number_plate,
        "serial_number": resource.serial_number,
        "seating_capacity": resource.seating_capacity,
        "item_description": resource.item_description,
        "identifier_label": resource.identifier_label,
        "identifier_value": resource.identifier_value,
        "notes": resource.notes,
        "buffer_before_minutes": resource.buffer_before_minutes,
        "buffer_after_minutes": resource.buffer_after_minutes,
        "effective_buffer_before": effective_buffers(resource)[0],
        "effective_buffer_after": effective_buffers(resource)[1],
        "total": total,
        "under_repair": repair,
        "allocated": allocated,
        "pending": pending,
        "available": available,
        "net_available": max(available - pending, 0),
        "utilisation_percent": percent,
        "utilisation_label": utilisation_label(allocated, usable),
        "is_active": resource.is_active,
        "retired_at": resource.retired_at,
        "retired_reason": resource.retired_reason,
        "created_at": resource.created_at,
        "updated_at": resource.updated_at,
        "can_edit": can_manage(profile, resource),
        "can_retire": can_retire(profile, resource),
        "adjust_kinds": allowed_kinds(profile, resource),
    }


def serialize_entry(entry):
    return {
        "id": entry.pk,
        "kind": entry.kind,
        "label": entry.get_kind_display(),
        "quantity": entry.quantity,
        "total_after": entry.total_after,
        "under_repair_after": entry.under_repair_after,
        "reason": entry.reason,
        "actor": entry.actor_name,
        "role": entry.actor_role,
        "created_at": entry.created_at,
    }


def serialize_allocation(allocation):
    ticket = allocation.service_request
    return {
        "id": allocation.pk,
        "ticket_number": allocation.ticket_number,
        "title": (ticket.title or ticket.category) if ticket else "",
        "requested_by": ticket.reportedBy if ticket else "",
        "quantity": allocation.quantity,
        "status": allocation.status,
        "status_label": allocation.get_status_display(),
        "starts_at": allocation.starts_at,
        "ends_at": allocation.ends_at,
        "issued_at": allocation.issued_at,
        "returned_at": allocation.returned_at,
        "condition": allocation.condition,
        "condition_label": allocation.get_condition_display() if allocation.condition else "",
        "over_capacity": allocation.over_capacity,
        "override_reason": allocation.override_reason,
        "override_by": _name_of(allocation.override_by),
    }


def _record(resource, actor, profile, kind, quantity=0, reason=""):
    return ResourceAdjustment.objects.create(
        resource=resource,
        kind=kind,
        quantity=quantity,
        total_after=resource.total_quantity,
        under_repair_after=resource.under_repair_quantity,
        reason=reason,
        actor=actor,
        actor_name=(profile.full_name or actor.get_username())[:150],
        actor_role=profile.role,
    )


def _queryset(scope):
    return Resource.objects.select_related(
        "department", "campus", "custodian__profile"
    ).filter(**scope)


def _check_custodian(user, department_id, campus_id):
    """A custodian is someone who works in the resource's department."""
    if user is None:
        return
    profile = getattr(user, "profile", None)
    roles = (ROLE_OFFICER, ROLE_SUPERVISOR, ROLE_DEPARTMENT_HEAD)
    if profile is None or profile.role not in roles or profile.department_id != department_id:
        raise ValidationError({"custodian": ["Choose someone who works in this department."]})
    if profile.role != ROLE_DEPARTMENT_HEAD and profile.campus_id != campus_id:
        raise ValidationError({"custodian": ["Choose someone who works on this campus."]})


# --- What identifies an item ------------------------------------------------

IDENTIFIER_LABELS = {
    Resource.FIELD_NUMBER_PLATE: "number plate",
    Resource.FIELD_SERIAL_NUMBER: "serial number",
    Resource.FIELD_SEATING_CAPACITY: "seating capacity",
    Resource.FIELD_ITEM_DESCRIPTION: "description",
    Resource.FIELD_IDENTIFIER_LABEL: "custom identifier",
    Resource.FIELD_IDENTIFIER_VALUE: "custom identifier",
}


def _tidy_plate(value):
    """One spelling for a plate: capitals, single spaces."""
    return " ".join(value.upper().split())


def _identifiers_for(resource_type):
    return Resource.IDENTIFIER_FIELDS.get(resource_type, ())


def _check_identifiers(resource_type, data, department_id, exclude_pk=None):
    """Refuse a detail the type does not have, and a plate or serial used twice."""

    allowed = _identifiers_for(resource_type)
    type_label = dict(Resource.TYPE_CHOICES).get(resource_type, "resource").lower()
    errors = {}
    for field, label in IDENTIFIER_LABELS.items():
        value = data.get(field)
        if value in (None, ""):
            continue
        if field not in allowed:
            errors[field] = [f"A {type_label} does not have a {label}."]

    plate = data.get(Resource.FIELD_NUMBER_PLATE)
    if plate and Resource.FIELD_NUMBER_PLATE not in errors:
        taken = Resource.objects.filter(number_plate__iexact=plate)
        if exclude_pk:
            taken = taken.exclude(pk=exclude_pk)
        other = taken.first()
        if other:
            errors[Resource.FIELD_NUMBER_PLATE] = [
                f"This number plate is already registered to {other.code}."
            ]

    serial = data.get(Resource.FIELD_SERIAL_NUMBER)
    if serial and Resource.FIELD_SERIAL_NUMBER not in errors:
        taken = Resource.objects.filter(
            department_id=department_id, serial_number__iexact=serial
        )
        if exclude_pk:
            taken = taken.exclude(pk=exclude_pk)
        other = taken.first()
        if other:
            errors[Resource.FIELD_SERIAL_NUMBER] = [
                f"This serial number is already registered to {other.code}."
            ]


    label = data.get(Resource.FIELD_IDENTIFIER_LABEL)
    value = data.get(Resource.FIELD_IDENTIFIER_VALUE)
    if not errors and (label or value):
        if value and not label:
            errors[Resource.FIELD_IDENTIFIER_LABEL] = [
                "Say what kind of identifier this is."
            ]
        elif label and not value:
            errors[Resource.FIELD_IDENTIFIER_VALUE] = [f"Enter the {label.lower()}."]
        else:
            taken = Resource.objects.filter(
                department_id=department_id,
                identifier_label__iexact=label,
                identifier_value__iexact=value,
            )
            if exclude_pk:
                taken = taken.exclude(pk=exclude_pk)
            other = taken.first()
            if other:
                errors[Resource.FIELD_IDENTIFIER_VALUE] = [
                    f"This {label.lower()} is already registered to {other.code}."
                ]
    if errors:
        raise ValidationError(errors)


def _identifier_fields():
    """The three optional details, as serializer fields."""

    return {
        Resource.FIELD_NUMBER_PLATE: serializers.CharField(
            max_length=30, required=False, allow_blank=True
        ),
        Resource.FIELD_SERIAL_NUMBER: serializers.CharField(
            max_length=100, required=False, allow_blank=True
        ),
        Resource.FIELD_SEATING_CAPACITY: serializers.IntegerField(
            min_value=1, max_value=100_000, required=False, allow_null=True
        ),
        Resource.FIELD_ITEM_DESCRIPTION: serializers.CharField(
            max_length=150, required=False, allow_blank=True
        ),
        Resource.FIELD_IDENTIFIER_LABEL: serializers.CharField(
            max_length=40, required=False, allow_blank=True
        ),
        Resource.FIELD_IDENTIFIER_VALUE: serializers.CharField(
            max_length=100, required=False, allow_blank=True
        ),
    }


# --- Input ------------------------------------------------------------------


class ResourceSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    resource_type = serializers.ChoiceField(choices=Resource.TYPE_CHOICES)
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all()
    )
    campus = serializers.PrimaryKeyRelatedField(queryset=Campus.objects.all())
    is_bookable = serializers.BooleanField(required=False, default=False)
    total_quantity = serializers.IntegerField(
        min_value=0, max_value=MAX_UNITS, required=False, default=0
    )
    custodian = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), required=False, allow_null=True
    )
    storage_location = serializers.CharField(
        max_length=150, required=False, allow_blank=True
    )
    number_plate = _identifier_fields()[Resource.FIELD_NUMBER_PLATE]
    serial_number = _identifier_fields()[Resource.FIELD_SERIAL_NUMBER]
    seating_capacity = _identifier_fields()[Resource.FIELD_SEATING_CAPACITY]
    item_description = _identifier_fields()[Resource.FIELD_ITEM_DESCRIPTION]
    identifier_label = _identifier_fields()[Resource.FIELD_IDENTIFIER_LABEL]
    identifier_value = _identifier_fields()[Resource.FIELD_IDENTIFIER_VALUE]
    notes = serializers.CharField(required=False, allow_blank=True)

    def validate_name(self, value):
        name = value.strip()
        if not name:
            raise serializers.ValidationError("Enter a name for this resource.")
        return name

    def validate_number_plate(self, value):
        return _tidy_plate(value)

    def validate_serial_number(self, value):
        return value.strip()

    def validate_identifier_label(self, value):
        return " ".join(value.split())

    def validate_identifier_value(self, value):
        return value.strip()

    def validate_item_description(self, value):
        return " ".join(value.split())


class ResourceEditSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False)
    resource_type = serializers.ChoiceField(
        choices=Resource.TYPE_CHOICES, required=False
    )
    is_bookable = serializers.BooleanField(required=False)
    custodian = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(), required=False, allow_null=True
    )
    storage_location = serializers.CharField(
        max_length=150, required=False, allow_blank=True
    )
    number_plate = _identifier_fields()[Resource.FIELD_NUMBER_PLATE]
    serial_number = _identifier_fields()[Resource.FIELD_SERIAL_NUMBER]
    seating_capacity = _identifier_fields()[Resource.FIELD_SEATING_CAPACITY]
    item_description = _identifier_fields()[Resource.FIELD_ITEM_DESCRIPTION]
    identifier_label = _identifier_fields()[Resource.FIELD_IDENTIFIER_LABEL]
    identifier_value = _identifier_fields()[Resource.FIELD_IDENTIFIER_VALUE]
    notes = serializers.CharField(required=False, allow_blank=True)
    # Setup time around a booking. Empty means "use the department's rule".
    buffer_before_minutes = serializers.IntegerField(
        required=False, allow_null=True, min_value=0, max_value=240
    )
    buffer_after_minutes = serializers.IntegerField(
        required=False, allow_null=True, min_value=0, max_value=240
    )

    def validate_name(self, value):
        name = value.strip()
        if not name:
            raise serializers.ValidationError("Enter a name for this resource.")
        return name

    def validate_number_plate(self, value):
        return _tidy_plate(value)

    def validate_serial_number(self, value):
        return value.strip()

    def validate_identifier_label(self, value):
        return " ".join(value.split())

    def validate_identifier_value(self, value):
        return value.strip()

    def validate_item_description(self, value):
        return " ".join(value.split())


class AdjustSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(
        choices=ADJUST_KINDS,
        error_messages={"invalid_choice": "Choose what changed."},
    )
    quantity = serializers.IntegerField(min_value=0, max_value=MAX_UNITS)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=1000)

    def validate(self, attrs):
        kind = attrs["kind"]
        attrs["reason"] = (attrs.get("reason") or "").strip()
        if kind != KIND_CORRECT and attrs["quantity"] < 1:
            raise serializers.ValidationError(
                {"quantity": ["Enter how many units, at least 1."]}
            )
        if kind in REASON_REQUIRED and not attrs["reason"]:
            raise serializers.ValidationError(
                {"reason": ["Please enter a reason for this change. It is kept in the history so everyone can see why the count changed."]}
            )
        return attrs


# --- Views ------------------------------------------------------------------


def _filters(params):
    query = Q()
    for key, field in (("department", "department_id"), ("campus", "campus_id")):
        raw = (params.get(key) or "").strip()
        if raw:
            if not raw.isdigit():
                raise ValidationError({key: ["Use the number of the %s." % key]})
            query &= Q(**{field: int(raw)})
    kind = (params.get("type") or "").strip()
    if kind:
        if kind not in dict(Resource.TYPE_CHOICES):
            raise ValidationError({"type": ["That is not a resource type."]})
        query &= Q(resource_type=kind)
    search = (params.get("search") or "").strip()
    if search:
        query &= (
            Q(name__icontains=search)
            | Q(storage_location__icontains=search)
            | Q(number_plate__icontains=search)
            | Q(serial_number__icontains=search)
            | Q(identifier_value__icontains=search)
            | Q(campus__name__icontains=search)
            | Q(department__name__icontains=search)
        )
        digits = search.upper().removeprefix("AST-")
        if digits.isdigit():
            query |= Q(pk=int(digits))
    return query


class ResourceListView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="The resource register",
        parameters=[
            OpenApiParameter("department", OpenApiTypes.INT, required=False),
            OpenApiParameter("campus", OpenApiTypes.INT, required=False),
            OpenApiParameter("type", OpenApiTypes.STR, required=False),
            OpenApiParameter("search", OpenApiTypes.STR, required=False),
            OpenApiParameter(
                "include_retired", OpenApiTypes.BOOL, required=False
            ),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        profile, scope = get_queue_scope(request.user)
        queryset = _queryset(scope).filter(_filters(request.query_params))
        if (request.query_params.get("include_retired") or "").lower() != "true":
            queryset = queryset.filter(is_active=True)
        resources = list(queryset)
        usage = usage_for([resource.pk for resource in resources])
        rows = [
            serialize_resource(resource, usage[resource.pk], profile)
            for resource in resources
        ]
        active = [row for row in rows if row["is_active"]]
        return Response(
            {
                "summary": {
                    "resources": len(active),
                    "total": sum(row["total"] for row in active),
                    "allocated": sum(row["allocated"] for row in active),
                    "available": sum(row["available"] for row in active),
                    "pending": sum(row["pending"] for row in active),
                },
                "scope": {
                    "role": profile.role,
                    "can_create": profile.role in MANAGE_ROLES,
                },
                "results": rows,
            }
        )

    @extend_schema(
        tags=["Resources"],
        summary="Register a resource",
        request=ResourceSerializer,
        responses={201: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        profile, _ = get_queue_scope(request.user)
        if profile.role not in MANAGE_ROLES:
            raise PermissionDenied("Only a supervisor, department head or administrator can register a resource.")
        serializer = ResourceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        department, campus = data["department"], data["campus"]
        if not _within_scope(profile, department.pk, campus.pk):
            raise PermissionDenied(
                "You can only register resources for your own department"
                + (" and campus." if profile.role == ROLE_SUPERVISOR else ".")
            )
        _check_custodian(data.get("custodian"), department.pk, campus.pk)
        _check_identifiers(data["resource_type"], data, department.pk)
        if Resource.objects.filter(
            department=department, campus=campus, name__iexact=data["name"]
        ).exists():
            raise ValidationError(
                {"name": ["This department already has a resource with that name on this campus."]}
            )
        with transaction.atomic():
            resource = Resource.objects.create(
                name=data["name"],
                resource_type=data["resource_type"],
                department=department,
                campus=campus,
                is_bookable=data.get("is_bookable", False),
                total_quantity=data.get("total_quantity", 0),
                custodian=data.get("custodian"),
                storage_location=data.get("storage_location", "").strip(),
                number_plate=data.get("number_plate", ""),
                serial_number=data.get("serial_number", ""),
                seating_capacity=data.get("seating_capacity"),
                item_description=data.get("item_description", ""),
                identifier_label=data.get("identifier_label", ""),
                identifier_value=data.get("identifier_value", ""),
                notes=data.get("notes", "").strip(),
                created_by=request.user,
            )
            _record(
                resource,
                request.user,
                profile,
                ResourceAdjustment.KIND_REGISTERED,
                quantity=resource.total_quantity,
                reason="Registered",
            )
        resource = _queryset({}).get(pk=resource.pk)
        usage = usage_for([resource.pk])[resource.pk]
        return Response(
            serialize_resource(resource, usage, profile),
            status=status.HTTP_201_CREATED,
        )


class ResourceDetailView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    def _get(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        return profile, get_object_or_404(_queryset(scope), pk=pk)

    @extend_schema(
        tags=["Resources"],
        summary="One resource and its history",
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request, pk):
        profile, resource = self._get(request, pk)
        usage = usage_for([resource.pk])[resource.pk]
        row = serialize_resource(resource, usage, profile)
        row["history"] = [
            serialize_entry(entry)
            for entry in resource.adjustments.all()[:HISTORY_LIMIT]
        ]
        row["allocations"] = [
            serialize_allocation(allocation)
            for allocation in resource.allocations.select_related(
                "service_request", "reserved_by__profile", "override_by__profile"
            ).order_by("-starts_at")[:ALLOCATION_LIMIT]
        ]
        return Response(row)

    @extend_schema(
        tags=["Resources"],
        summary="Change a resource's details",
        request=ResourceEditSerializer,
        responses=OpenApiTypes.OBJECT,
    )
    def patch(self, request, pk):
        profile, resource = self._get(request, pk)
        if not can_manage(profile, resource):
            raise PermissionDenied("You cannot change this resource.")
        serializer = ResourceEditSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "name" in data and Resource.objects.filter(
            department=resource.department,
            campus=resource.campus,
            name__iexact=data["name"],
        ).exclude(pk=resource.pk).exists():
            raise ValidationError(
                {"name": ["This department already has a resource with that name on this campus."]}
            )
        if "custodian" in data:
            _check_custodian(data["custodian"], resource.department_id, resource.campus_id)
        final_type = data.get("resource_type", resource.resource_type)
        _check_identifiers(
            final_type, data, resource.department_id, exclude_pk=resource.pk
        )
        if (
            "buffer_before_minutes" in data or "buffer_after_minutes" in data
        ) and profile.role not in RETIRE_ROLES:
            raise PermissionDenied(
                "Only a department head or an administrator can change the setup time."
            )
        changed = []
        with transaction.atomic():
            resource = Resource.objects.select_for_update().get(pk=resource.pk)
            for field in (
                "name",
                "resource_type",
                "is_bookable",
                "custodian",
                "storage_location",
                "number_plate",
                "serial_number",
                "seating_capacity",
                "item_description",
                "identifier_label",
                "identifier_value",
                "notes",
                "buffer_before_minutes",
                "buffer_after_minutes",
            ):
                if field in data:
                    value = data[field]
                    if isinstance(value, str):
                        value = value.strip()
                    if getattr(resource, field) != value:
                        setattr(resource, field, value)
                        changed.append(field.replace("_", " "))
            # Changing the type drops the details the new type does not have.
            for field in IDENTIFIER_LABELS:
                if field in _identifiers_for(resource.resource_type):
                    continue
                if getattr(resource, field) not in ("", None):
                    setattr(resource, field, None if field == Resource.FIELD_SEATING_CAPACITY else "")
                    label = IDENTIFIER_LABELS[field]
                    if label not in changed:
                        changed.append(label)
            if changed:
                resource.save()
                _record(
                    resource,
                    request.user,
                    profile,
                    ResourceAdjustment.KIND_EDITED,
                    reason="Changed: " + ", ".join(changed),
                )
        resource = _queryset({}).get(pk=resource.pk)
        usage = usage_for([resource.pk])[resource.pk]
        return Response(serialize_resource(resource, usage, profile))


class ResourceAdjustView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="Change a resource's count",
        request=AdjustSerializer,
        responses=OpenApiTypes.OBJECT,
    )
    def post(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        resource = get_object_or_404(_queryset(scope), pk=pk)
        serializer = AdjustSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        kind = serializer.validated_data["kind"]
        quantity = serializer.validated_data["quantity"]
        reason = serializer.validated_data["reason"]

        if kind not in allowed_kinds(profile, resource):
            raise PermissionDenied("You cannot make this change to this resource.")
        if not resource.is_active:
            raise ValidationError({"kind": ["This resource is retired. Restore it first."]})

        with transaction.atomic():
            resource = Resource.objects.select_for_update().get(pk=resource.pk)
            # Units promised for any time, not just now, cannot be taken away.
            allocated = peak_holds(resource)
            total = resource.total_quantity
            repair = resource.under_repair_quantity
            working = total - repair

            if kind == KIND_ADD:
                total += quantity
            elif kind == KIND_REMOVE:
                free = working - allocated
                if quantity > free:
                    raise ValidationError(
                        {"quantity": [f"Only {max(free, 0)} units are free to remove."]}
                    )
                total -= quantity
            elif kind == KIND_LOST:
                free = working - allocated
                if quantity > free:
                    raise ValidationError(
                        {"quantity": [f"Only {max(free, 0)} units are free to mark as lost."]}
                    )
                total -= quantity
            elif kind == KIND_DISPOSE:
                if quantity > repair:
                    raise ValidationError(
                        {"quantity": [f"Only {repair} units are under repair to write off."]}
                    )
                total -= quantity
                repair -= quantity
            elif kind == KIND_REPAIR:
                free = working - allocated
                if quantity > free:
                    raise ValidationError(
                        {"quantity": [f"Only {max(free, 0)} units are free to send for repair."]}
                    )
                repair += quantity
            elif kind == KIND_REPAIRED:
                if quantity > repair:
                    raise ValidationError(
                        {"quantity": [f"Only {repair} units are under repair."]}
                    )
                repair -= quantity
            else:  # KIND_CORRECT: the count is now exactly this many
                if quantity < repair + allocated:
                    raise ValidationError(
                        {
                            "quantity": [
                                f"At least {repair + allocated} are needed: "
                                f"{repair} under repair and {allocated} promised to requests."
                            ]
                        }
                    )
                total = quantity

            resource.total_quantity = total
            resource.under_repair_quantity = repair
            resource.save(update_fields=["total_quantity", "under_repair_quantity", "updated_at"])
            _record(
                resource,
                request.user,
                profile,
                HISTORY_KIND[kind],
                quantity=quantity,
                reason=reason,
            )

        resource = _queryset({}).get(pk=resource.pk)
        usage = usage_for([resource.pk])[resource.pk]
        return Response(serialize_resource(resource, usage, profile))


class RetireSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=("retire", "restore"))
    reason = serializers.CharField(required=False, allow_blank=True, max_length=1000)

    def validate(self, attrs):
        attrs["reason"] = (attrs.get("reason") or "").strip()
        if attrs["action"] == "retire" and not attrs["reason"]:
            raise serializers.ValidationError(
                {"reason": ["Say why this resource is being retired."]}
            )
        return attrs


class ResourceRetireView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseRegister]

    @extend_schema(
        tags=["Resources"],
        summary="Retire or restore a resource",
        request=RetireSerializer,
        responses=OpenApiTypes.OBJECT,
    )
    def post(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        resource = get_object_or_404(_queryset(scope), pk=pk)
        if not can_retire(profile, resource):
            raise PermissionDenied(
                "Only a department head or an administrator can retire a resource."
            )
        serializer = RetireSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        action = serializer.validated_data["action"]
        reason = serializer.validated_data["reason"]

        with transaction.atomic():
            resource = Resource.objects.select_for_update().get(pk=resource.pk)
            if action == "retire":
                if not resource.is_active:
                    raise ValidationError({"action": ["This resource is already retired."]})
                if resource.allocations.filter(
                    status__in=ResourceAllocation.HOLDING
                ).exists():
                    raise ValidationError(
                        {"action": ["Units are still out or reserved. Take them back first."]}
                    )
                resource.is_active = False
                resource.retired_at = timezone.now()
                resource.retired_reason = reason
                kind = ResourceAdjustment.KIND_RETIRED
            else:
                if resource.is_active:
                    raise ValidationError({"action": ["This resource is not retired."]})
                resource.is_active = True
                resource.retired_at = None
                resource.retired_reason = ""
                kind = ResourceAdjustment.KIND_RESTORED
            resource.save()
            _record(resource, request.user, profile, kind, reason=reason)

        resource = _queryset({}).get(pk=resource.pk)
        usage = usage_for([resource.pk])[resource.pk]
        return Response(serialize_resource(resource, usage, profile))
