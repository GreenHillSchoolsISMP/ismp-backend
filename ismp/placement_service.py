"""Granting and placing a person, by hand.

Auth answers "what is this person's job" and :mod:`ismp.auth_roles` records the
answer in :class:`~ismp.models.RoleGrant`. It cannot answer "where": the claim
lists ``campuses`` and ``departments`` independently, so pairing them would
invent a fact. That pairing is therefore an administrator's decision, and this
module is where it is made.

Two invariants are enforced here rather than trusted to callers:

* A placement names a pairing that :class:`~ismp.models.CampusDepartmentOffering`
  already records. "ICT at Buwaate" becomes a placement only if somebody said
  ICT runs at Buwaate. A department-wide placement is offered as a deliberate
  third shape, because it is a real organisational fact ("the Head of ICT
  oversees every campus") and not something to be inferred from a campus row.
* Nothing is deleted. Withdrawing a placement sets ``revoked_at`` and a reason,
  so an audit entry that names it keeps meaning the same thing afterwards.

There is no "just use the profile columns" fallback: the profile is display
data now, and a call that cannot satisfy the rules here raises rather than
quietly writing authority that the engine will not honour.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from ismp import access
from ismp.models import (
    ADMINISTRATOR_ROLE_CODE,
    SCOPE_CAMPUS,
    SCOPE_DEPARTMENT,
    SCOPE_ORGANISATION,
    SCOPE_SCHOOL,
    Campus,
    CampusDepartmentOffering,
    Department,
    RoleGrant,
    RolePlacement,
    School,
    SchoolDepartmentOffering,
    UserContext,
)


class PlacementError(ValueError):
    """A request that cannot be honoured as stated."""


# ---------------------------------------------------------------------------
# Offerings: the facts placements are allowed to name
# ---------------------------------------------------------------------------


def offer_campus_department(campus, department, *, active=True):
    """Record that ``department`` runs at ``campus``. Idempotent."""

    offering, _ = CampusDepartmentOffering.objects.get_or_create(
        campus=campus,
        department=department,
        defaults={"is_active": active},
    )
    if offering.is_active != active:
        offering.is_active = active
        offering.save(update_fields=["is_active"])
        if not active:
            _withdraw_placements_naming_offering(campus_offering=offering)
    return offering


def offer_school_department(school, department, *, active=True):
    """Record that ``department`` runs in ``school``. Idempotent."""

    offering, _ = SchoolDepartmentOffering.objects.get_or_create(
        school=school,
        department=department,
        defaults={"is_active": active},
    )
    if offering.is_active != active:
        offering.is_active = active
        offering.save(update_fields=["is_active"])
        if not active:
            _withdraw_placements_naming_offering(school_offering=offering)
    return offering


def _withdraw_placements_naming_offering(*, campus_offering=None, school_offering=None):
    """Deactivating an offering withdraws the placements that depended on it.

    The engine already ignores a placement whose offering is inactive, so this
    is not what makes them stop working; it is what stops the picker offering a
    campus that no longer runs the department, and what gives the revocation a
    reason a person can read.
    """

    queryset = RolePlacement.objects.filter(
        is_active=True,
        revoked_at__isnull=True,
    )
    if campus_offering is not None:
        queryset = queryset.filter(campus_offering=campus_offering)
    if school_offering is not None:
        queryset = queryset.filter(school_offering=school_offering)

    # One write for the placements, and a second for any context that had
    # selected one of them by name. An ALL context needs neither: its scope is
    # recomputed from the live placements on every request.
    from ismp.context_service import revoke_naming_offering

    revoke_naming_offering(
        campus_offering_ids=[campus_offering.pk] if campus_offering else None,
        school_offering_ids=[school_offering.pk] if school_offering else None,
        reason=UserContext.REASON_OFFERING_INACTIVE,
    )

    now = timezone.now()
    queryset.update(
        revoked_at=now,
        is_active=False,
        revocation_reason=UserContext.REASON_OFFERING_INACTIVE,
    )


# ---------------------------------------------------------------------------
# Grants
# ---------------------------------------------------------------------------


def grant_role(user, role_code, *, source=RoleGrant.SOURCE_ADMIN):
    """Give ``user`` a role. Idempotent; re-grants a withdrawn grant."""

    role_code = str(role_code or "").strip()
    if not role_code:
        raise PlacementError("A role code is required.")

    with transaction.atomic():
        live = RoleGrant.objects.filter(
            user=user, role_code=role_code, revoked_at__isnull=True
        ).first()
        if live is not None:
            return live
        # A revoked row still holds the unique slot only when live, so the
        # historical row is kept and a fresh one is written with its own
        # granted_at. That keeps "granted on" honest.
        return RoleGrant.objects.create(user=user, role_code=role_code, source=source)


def revoke_role(user, role_code, *, reason=UserContext.REASON_REVOKED_GRANT):
    """Withdraw a role, and with it every placement and context that used it."""

    now = timezone.now()
    with transaction.atomic():
        RoleGrant.objects.filter(
            user=user, role_code=role_code, revoked_at__isnull=True
        ).update(revoked_at=now, revocation_reason=reason)

        placements = RolePlacement.objects.filter(
            user=user, role_code=role_code, revoked_at__isnull=True
        )
        revoked_ids = list(placements.values_list("pk", flat=True))
        placements.update(
            revoked_at=now, is_active=False, revocation_reason=reason
        )

        UserContext.objects.filter(
            user=user, role_code=role_code, revoked_at__isnull=True
        ).update(revoked_at=now, revocation_reason=reason)

        return {"placements": revoked_ids}


# ---------------------------------------------------------------------------
# Placements
# ---------------------------------------------------------------------------


def place(user, role_code, *, campus=None, department=None, school=None,
          scope_kind=None, is_default=False, source=RoleGrant.SOURCE_ADMIN):
    """Put ``role_code`` somewhere for ``user``. Returns the placement.

    The shape is decided by what was named, and only the shapes the database
    allows are producible from here:

    ``school`` (+ ``department`` or the school offering's department)
        a school placement, which reaches its campus through ``school.campus``
    ``campus`` + ``department``
        a campus placement, which must match a live campus offering
    ``department`` alone
        a department-wide placement, created only when asked for explicitly

    An Administrator is the only role that can be placed organisation-wide, and
    is placed that way automatically, because "Administrator of one campus" is
    not a thing the engine can express.
    """

    role_code = str(role_code or "").strip()
    if not role_code:
        raise PlacementError("A role code is required.")

    with transaction.atomic():
        grant_role(user, role_code, source=source)

        if role_code == ADMINISTRATOR_ROLE_CODE or scope_kind == SCOPE_ORGANISATION:
            return _place_organisation(user, role_code, source=source,
                                       is_default=is_default)

        if school is not None:
            return _place_school(
                user, role_code, school, department,
                is_default=is_default, source=source,
            )

        if campus is not None:
            return _place_campus(
                user, role_code, campus, department,
                is_default=is_default, source=source,
            )

        if department is not None:
            return _place_department(
                user, role_code, department,
                is_default=is_default, source=source,
            )

    raise PlacementError(
        "Name a school, a campus with its department, or a department."
    )


def _place_organisation(user, role_code, *, is_default, source):
    existing = RolePlacement.objects.filter(
        user=user,
        role_code=role_code,
        scope_kind=SCOPE_ORGANISATION,
        revoked_at__isnull=True,
    ).first()
    if existing is not None:
        return existing
    return _create(
        user,
        role_code,
        SCOPE_ORGANISATION,
        is_default=is_default,
        source=source,
    )


def _place_school(user, role_code, school, department, *, is_default, source):
    if not isinstance(school, School):
        raise PlacementError("school must be a School instance.")

    department = department or _department_of_school_offering(school)
    if department is None:
        raise PlacementError(
            f"{school} has no active department offering, so no placement can "
            "name it. Record which department runs there first."
        )

    offering = SchoolDepartmentOffering.objects.filter(
        school=school, department=department, is_active=True
    ).first()
    if offering is None:
        raise PlacementError(
            f"{department} does not run in {school}. Record the offering first."
        )

    existing = RolePlacement.objects.filter(
        user=user,
        role_code=role_code,
        school_offering=offering,
        scope_kind=SCOPE_SCHOOL,
        revoked_at__isnull=True,
    ).first()
    if existing is not None:
        return existing
    return _create(
        user,
        role_code,
        SCOPE_SCHOOL,
        school_offering=offering,
        is_default=is_default,
        source=source,
    )


def _place_campus(user, role_code, campus, department, *, is_default, source):
    if not isinstance(campus, Campus):
        raise PlacementError("campus must be a Campus instance.")
    if department is None:
        raise PlacementError(
            f"A campus placement must name its department; {campus} runs "
            "several. Pass a department, or place the person department-wide."
        )

    offering = CampusDepartmentOffering.objects.filter(
        campus=campus, department=department, is_active=True
    ).first()
    if offering is None:
        raise PlacementError(
            f"{department} does not run at {campus}. Record the offering first, "
            "or place the person department-wide."
        )

    existing = RolePlacement.objects.filter(
        user=user,
        role_code=role_code,
        campus_offering=offering,
        scope_kind=SCOPE_CAMPUS,
        revoked_at__isnull=True,
    ).first()
    if existing is not None:
        return existing
    return _create(
        user,
        role_code,
        SCOPE_CAMPUS,
        campus_offering=offering,
        is_default=is_default,
        source=source,
    )


def _place_department(user, role_code, department, *, is_default, source):
    if not isinstance(department, Department):
        raise PlacementError("department must be a Department instance.")

    existing = RolePlacement.objects.filter(
        user=user,
        role_code=role_code,
        department=department,
        scope_kind=SCOPE_DEPARTMENT,
        revoked_at__isnull=True,
    ).first()
    if existing is not None:
        return existing
    return _create(
        user,
        role_code,
        SCOPE_DEPARTMENT,
        department=department,
        is_default=is_default,
        source=source,
    )


def _department_of_school_offering(school):
    """The single department ``school`` offers, or ``None`` when ambiguous."""

    departments = list(
        SchoolDepartmentOffering.objects.filter(school=school, is_active=True)
        .values_list("department_id", flat=True)
        .distinct()[:2]
    )
    if len(departments) != 1:
        return None
    return Department.objects.filter(pk=departments[0]).first()


def _create(user, role_code, scope_kind, *, is_default=False, source,
            campus=None, school=None, department=None,
            campus_offering=None, school_offering=None):
    if is_default:
        # At most one default per role: the partial unique index would raise,
        # but clearing the previous one is what a person actually means.
        RolePlacement.objects.filter(
            user=user,
            role_code=role_code,
            is_default=True,
            revoked_at__isnull=True,
        ).update(is_default=False)

    return RolePlacement.objects.create(
        user=user,
        role_code=role_code,
        scope_kind=scope_kind,
        source=source,
        campus=campus,
        school=school,
        department=department,
        campus_offering=campus_offering,
        school_offering=school_offering,
        is_default=is_default,
    )


def revoke_placement(placement, reason=UserContext.REASON_REVOKED_PLACEMENT):
    """Withdraw one placement, and any context that had selected it."""

    from ismp.context_service import revoke_naming_placement

    now = timezone.now()
    with transaction.atomic():
        if placement.revoked_at is None:
            RolePlacement.objects.filter(pk=placement.pk).update(
                revoked_at=now, is_active=False, revocation_reason=reason
            )
            placement.revoked_at = now
            placement.is_active = False
            placement.revocation_reason = reason
        revoke_naming_placement(placement, reason)
    return placement


def revoke_placement_for(user, role_code, reason=UserContext.REASON_REVOKED_PLACEMENT):
    """Withdraw every placement of one role. Returns how many were withdrawn."""

    placements = list(
        RolePlacement.objects.filter(
            user=user, role_code=role_code, revoked_at__isnull=True
        )
    )
    for placement in placements:
        revoke_placement(placement, reason)
    return len(placements)


# ---------------------------------------------------------------------------
# Reading it back
# ---------------------------------------------------------------------------


def describe(user):
    """The whole authorization picture for one account, for an admin screen."""

    grants = list(
        RoleGrant.objects.filter(user=user, revoked_at__isnull=True).order_by(
            "role_code"
        )
    )
    placements = access.live_placements(user)
    context = access.live_context_row(user)

    return {
        "roles": [
            {
                "role_code": grant.role_code,
                "role_label": access.role_label_for_code(grant.role_code),
                "source": grant.source,
                "granted_at": grant.granted_at,
            }
            for grant in grants
        ],
        "placements": [ref.as_dict() for ref in placements],
        "context": (
            access.scope_for_context(user, context).describe()
            if context is not None
            else None
        ),
        "operational": access.placements_enabled(),
    }
