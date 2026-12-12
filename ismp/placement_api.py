"""The calls an Administrator makes about other people's roles and places.

``GET    /api/v1/admin/placements/?user=<id>``   the whole picture for an account
``POST   /api/v1/admin/placements/``             grant a role and place it
``DELETE /api/v1/admin/placements/``             withdraw one placement

``GET    /api/v1/admin/offerings/``               which department runs where
``POST   /api/v1/admin/offerings/``               record that it does
``PATCH  /api/v1/admin/offerings/``               stop it running there

Two things are deliberately not possible here. There is no call that sets a
person's *active* context -- that is the account's own decision, made through
``/api/v1/auth/context/``. And there is no call that edits ``UserProfile.role``
or ``UserProfile.campus``: those columns are the assumption being retired, and
writing to them from an admin screen would keep it alive.

These endpoints answer while ``ISMP_PLACEMENTS_ENABLED`` is off as well, on
purpose. A staged rollout needs the data in place *before* the switch is
thrown, and an administrator cannot enter it through a door that only opens
afterwards. While the engine is off, "an Administrator" still means the legacy
profile role, so the door is no wider than it is today.
"""

from __future__ import annotations

from drf_spectacular.utils import extend_schema
from django.contrib.auth import get_user_model
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access, placement_service
from ismp.campus_queue import ROLE_ADMINISTRATOR
from ismp.models import (
    Campus,
    CampusDepartmentOffering,
    Department,
    RolePlacement,
    School,
    SchoolDepartmentOffering,
)


def _require_administrator(request):
    """Who may use these calls, in both worlds.

    With the engine on, the only Administrator is one holding the
    organisation-wide placement -- the same answer ``IsAdministrator`` gives
    everywhere else. With it off, the legacy profile role is still the record,
    so that is what is consulted. Both paths refuse rather than allow.
    """

    if access.placements_enabled():
        if access.live_placements(request.user, access.ADMINISTRATOR_ROLE_CODE):
            return
        raise access.NotPermitted()

    profile = getattr(request.user, "profile", None)
    if profile is not None and profile.role == ROLE_ADMINISTRATOR:
        return
    raise access.NotPermitted()


def _user_or_400(user_id):
    if not user_id:
        raise ValidationError({"user": ["An account id is required."]})
    User = get_user_model()
    user = User.objects.filter(pk=user_id).first()
    if user is None:
        raise ValidationError({"user": ["No such account."]})
    return user


def _offering_payload(kind, offering):
    if kind == "campus":
        return {
            "kind": "campus",
            "id": offering.pk,
            "campus_id": offering.campus_id,
            "campus": offering.campus.name,
            "department_id": offering.department_id,
            "department": offering.department.name,
            "is_active": offering.is_active,
        }
    return {
        "kind": "school",
        "id": offering.pk,
        "school_id": offering.school_id,
        "school": offering.school.name,
        "campus_id": offering.school.campus_id,
        "department_id": offering.department_id,
        "department": offering.department.name,
        "is_active": offering.is_active,
    }


# ---------------------------------------------------------------------------
# Placements
# ---------------------------------------------------------------------------


class PlaceGrantRequest(serializers.Serializer):
    user = serializers.IntegerField()
    role_code = serializers.CharField()
    campus_id = serializers.IntegerField(required=False, allow_null=True)
    department_id = serializers.IntegerField(required=False, allow_null=True)
    school_id = serializers.IntegerField(required=False, allow_null=True)
    is_default = serializers.BooleanField(default=False)


def _named(model, value, label):
    if value in (None, ""):
        return None
    row = model.objects.filter(pk=value).first()
    if row is None:
        raise ValidationError({label: [f"No such {label.replace('_id', '')}."]})
    return row


@extend_schema(exclude=True)
class PlacementAdminView(APIView):
    """Read one account's picture, add a placement, withdraw a placement."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        _require_administrator(request)
        user = _user_or_400(request.query_params.get("user"))
        try:
            payload = placement_service.describe(user)
        except (access.ContextSuperseded, access.NoPlacementError):
            # A live context whose placement was withdrawn. The picture is the
            # point of the call, so report the fact rather than failing it.
            payload = {
                "roles": [],
                "placements": [
                    ref.as_dict() for ref in access.live_placements(user)
                ],
                "context": None,
                "stale_context": True,
                "operational": access.placements_enabled(),
            }
        payload["user"] = user.pk
        payload["username"] = user.get_username()
        return Response(payload)

    def post(self, request):
        _require_administrator(request)
        serializer = PlaceGrantRequest(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        user = _user_or_400(data["user"])
        campus = _named(Campus, data.get("campus_id"), "campus_id")
        department = _named(Department, data.get("department_id"), "department_id")
        school = _named(School, data.get("school_id"), "school_id")

        try:
            placement = placement_service.place(
                user,
                data["role_code"],
                campus=campus,
                department=department,
                school=school,
                is_default=data["is_default"],
            )
        except placement_service.PlacementError as error:
            raise ValidationError({"detail": str(error)}) from error

        return Response(
            {
                "placement_id": placement.pk,
                "role_code": placement.role_code,
                "scope_kind": placement.scope_kind,
                "is_default": placement.is_default,
            },
            status=status.HTTP_201_CREATED,
        )

    def delete(self, request):
        _require_administrator(request)
        placement_id = request.query_params.get("placement") or request.data.get(
            "placement"
        )
        if not placement_id:
            raise ValidationError(
                {"placement": ["A placement id is required."]}
            )
        placement = RolePlacement.objects.filter(pk=placement_id).first()
        if placement is None:
            raise ValidationError({"placement": ["No such placement."]})
        placement_service.revoke_placement(placement)
        return Response(status=status.HTTP_204_NO_CONTENT)


class GrantRevokeRequest(serializers.Serializer):
    user = serializers.IntegerField()
    role_code = serializers.CharField()


@extend_schema(exclude=True)
class GrantAdminView(APIView):
    """Withdraw a whole role -- the placement rows go with it."""

    permission_classes = [IsAuthenticated]

    def delete(self, request):
        _require_administrator(request)
        serializer = GrantRevokeRequest(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = _user_or_400(serializer.validated_data["user"])
        revoked = placement_service.revoke_role(
            user, serializer.validated_data["role_code"]
        )
        return Response({"revoked_placements": revoked["placements"]})


# ---------------------------------------------------------------------------
# Offerings
# ---------------------------------------------------------------------------


class OfferingRequest(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["campus", "school"])
    campus_id = serializers.IntegerField(required=False, allow_null=True)
    school_id = serializers.IntegerField(required=False, allow_null=True)
    department_id = serializers.IntegerField()
    is_active = serializers.BooleanField(default=True)


@extend_schema(exclude=True)
class OfferingAdminView(APIView):
    """Which department genuinely runs where."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        _require_administrator(request)
        payload = [
            _offering_payload("campus", row)
            for row in CampusDepartmentOffering.objects.select_related(
                "campus", "department"
            )
        ]
        payload.extend(
            _offering_payload("school", row)
            for row in SchoolDepartmentOffering.objects.select_related(
                "school__campus", "department"
            )
        )
        return Response({"offerings": payload})

    def post(self, request):
        _require_administrator(request)
        serializer = OfferingRequest(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        department = _named(Department, data["department_id"], "department_id")

        if data["kind"] == "campus":
            campus = _named(Campus, data.get("campus_id"), "campus_id")
            if campus is None:
                raise ValidationError({"campus_id": ["A campus is required."]})
            offering = placement_service.offer_campus_department(
                campus, department, active=data["is_active"]
            )
            return Response(
                _offering_payload("campus", offering),
                status=status.HTTP_201_CREATED,
            )

        school = _named(School, data.get("school_id"), "school_id")
        if school is None:
            raise ValidationError({"school_id": ["A school is required."]})
        offering = placement_service.offer_school_department(
            school, department, active=data["is_active"]
        )
        return Response(
            _offering_payload("school", offering), status=status.HTTP_201_CREATED
        )

    def patch(self, request):
        _require_administrator(request)
        serializer = OfferingRequest(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if data["kind"] == "campus":
            offering = CampusDepartmentOffering.objects.filter(
                campus_id=data.get("campus_id"),
                department_id=data["department_id"],
            ).first()
        else:
            offering = SchoolDepartmentOffering.objects.filter(
                school_id=data.get("school_id"),
                department_id=data["department_id"],
            ).first()
        if offering is None:
            raise ValidationError({"detail": ["No such offering."]})

        # Deactivating withdraws the placements that named it, without deleting
        # a single placement row -- that is the whole reason the offering exists.
        if data["kind"] == "campus":
            offering = placement_service.offer_campus_department(
                offering.campus, offering.department, active=data["is_active"]
            )
        else:
            offering = placement_service.offer_school_department(
                offering.school, offering.department, active=data["is_active"]
            )
        return Response(_offering_payload(data["kind"], offering))
