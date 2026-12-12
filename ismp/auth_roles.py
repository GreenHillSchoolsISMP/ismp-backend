"""Turn the ISMP role codes Auth sends into ISMP's own role labels.

Auth owns the decision: a person's ISMP role is granted there, travels in the
``roles`` claim, and is copied onto ``UserProfile.role`` on every sign-in. That
is why nothing in ISMP assigns a role from the claims without passing through
this module -- the mapping lives in exactly one place, so a typo cannot become
two different answers.

Two rules matter more than the mapping itself:

* **Unknown or missing means "Staff".** A code ISMP does not recognise, a
  claim that is not a list, a token issued before roles were sent at all --
  every one of those lands on the least privileged label, never on
  "Administrator".
* **The most privileged code wins.** A person may hold more than one code --
  Auth grants ``ismp.staff`` alongside ``ismp.administrator`` when the account
  carries both -- and the higher one is the job they actually do. The last
  match in :data:`ROLE_ORDER` therefore decides, so Staff + Administrator is
  stored as Administrator, never demoted to Staff.

The labels on the right must match ``UserProfile.ROLE_CHOICES`` exactly;
``test_auth_roles.py`` asserts that, because a mismatch would be stored happily by
the CharField and then show up as an unknown role in the interface.

A claim may name a role three ways, all compared case-insensitively:

* a code with the ISMP prefix -- ``ismp.administrator``;
* a code prefixed with an older system name -- the system was once called
  "Incident Service Management", so ``incident_service_management.administrator``
  has to keep working (see :func:`ismp.auth_systems.ismp_system_names`);
* the bare role name Auth shows -- ``Administrator``, ``Action Officer``.
"""

import logging

from django.utils.text import slugify
from django.utils import timezone

from ismp.auth_systems import ismp_system_names

logger = logging.getLogger(__name__)

ISMP_ROLE_PREFIX = "ismp."

# The label used whenever the claims do not carry a code we understand.
DEFAULT_ROLE_CODE = "ismp.staff"
DEFAULT_ROLE = "Staff"


# Code -> the label ISMP stores. Keep in step with UserProfile.ROLE_CHOICES.
ROLE_BY_CODE = {
    "ismp.staff": "Staff",
    "ismp.teacher": "Teacher",
    "ismp.public_reporter": "Public Reporter",
    "ismp.action_officer": "Action Officer",
    "ismp.department_supervisor": "Department Supervisor",
    "ismp.department_head": "Department Head",
    "ismp.administrator": "Administrator",
}

# Least privileged first: this is the tie-break when more than one code is
# present. The highest code present wins, so holding several grants gives the
# person the strongest job they were given, not the weakest.
ROLE_ORDER = (
    "ismp.staff",
    "ismp.teacher",
    "ismp.public_reporter",
    "ismp.action_officer",
    "ismp.department_supervisor",
    "ismp.department_head",
    "ismp.administrator",
)


def _name_key(text):
    """The key a role name and a code suffix share: "Action Officer"."""
    return slugify(text).replace("-", "_").strip("_")


# Role label -> code, so a bare name is understood as well as a code.
_CODE_BY_ROLE_NAME = {
    _name_key(label): code for code, label in ROLE_BY_CODE.items()
}


def _system_prefixes():
    """Every prefix a role code may carry: the current and older system names."""
    prefixes = {ISMP_ROLE_PREFIX}
    for name in ismp_system_names():
        code = _name_key(name)
        if code:
            prefixes.add(code + ".")
    return prefixes


def _find_code(value):
    """The code a claim value names, or ``None`` when it names none of ours."""
    if not isinstance(value, str):
        return None
    key = value.strip().lower()
    if not key:
        return None
    if key in ROLE_BY_CODE:
        return key
    for prefix in _system_prefixes():
        if key.startswith(prefix):
            code = _CODE_BY_ROLE_NAME.get(_name_key(key[len(prefix):]))
            if code is not None:
                return code
    return _CODE_BY_ROLE_NAME.get(_name_key(key))


# Role names used before the rename. A token issued earlier, or an Auth
# deployment that has not switched yet, may still send them. They land on the
# new roles so nobody is locked out whichever system is updated first.
LEGACY_ROLE_KEYS = {
    "campus_action_officer": "ismp.action_officer",
    "student": "ismp.public_reporter",
    "parent": "ismp.public_reporter",
}


def _code(value):
    """The code a claim value names, with the retired role names mapped across."""
    if isinstance(value, str):
        key = value.strip().lower()
        candidates = [_name_key(key)]
        for prefix in _system_prefixes():
            if key.startswith(prefix):
                candidates.append(_name_key(key[len(prefix):]))
        for candidate in candidates:
            if candidate in LEGACY_ROLE_KEYS:
                return LEGACY_ROLE_KEYS[candidate]
    return _find_code(value)


def codes_from_claims(claims):
    """Every ISMP role code in the claims, de-duplicated.

    ``roles`` is the list Auth sends. ``role`` is also read because an older
    token may carry the code there on its own, and ignoring it would silently
    demote that person.
    """
    claims = claims or {}
    raw = claims.get("roles")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raw = []

    codes = []
    for item in raw:
        code = _code(item)
        if code is not None and code not in codes:
            codes.append(code)

    single = _code(claims.get("role"))
    if single is not None and single not in codes:
        codes.append(single)
    return codes


def role_from_claims(claims):
    """The ``UserProfile.role`` label these claims describe.

    The most privileged code present wins: someone holding ``ismp.staff`` and
    ``ismp.administrator`` at once is stored as an Administrator.
    """
    granted = set(codes_from_claims(claims))
    for code in reversed(ROLE_ORDER):
        if code in granted:
            return ROLE_BY_CODE[code]
    return DEFAULT_ROLE


def sync_role(profile, claims):
    """Copy the role Auth grants in ``claims`` onto an existing profile.

    Returns True when the stored label changed. Only the role is written, so a
    sign-in or a token renewal can never disturb the campus, department and
    notes ISMP owns. A code that is no longer in the claims drops the person to
    :data:`DEFAULT_ROLE`, because Auth removing a role must take effect.
    """
    role = role_from_claims(claims)
    if profile.role == role:
        return False
    profile.role = role
    profile.save(update_fields=["role"])
    return True


def _roles_asserted(claims):
    """Whether these claims actually say anything about roles.

    An older token may carry no ``roles``/``role`` key at all. That is Auth
    being silent, not Auth withdrawing everything, and the two must not be
    treated alike: only an answer may revoke.
    """

    claims = claims or {}
    return claims.get("roles") is not None or claims.get("role") is not None


def sync_grants(profile, claims):
    """Persist the role codes Auth asserts into :class:`RoleGrant`.

    ``UserProfile.role`` holds only the strongest label, which cannot describe
    somebody who is a Supervisor on one campus and an Action Officer on
    another, so eligibility is recorded here as one row per code.

    Two rules make this safe to run on every sign-in and token renewal:

    * **Only a real answer revokes.** Callers pass the claims Auth just
      returned; a failed or missing fetch is a different code path that never
      reaches this function. If the claims do not mention roles at all, the
      existing grants are left exactly as they are.
    * **The staff floor always applies.** Somebody Auth describes with no
      recognised code is Staff, which is what :func:`role_from_claims` decides
      for the profile label. The grant table agrees with it rather than
      leaving the account with no role at all.

    A withdrawn grant also withdraws the placements that depended on it,
    because a placement without its grant is authority nobody can exercise and
    a picker entry that would fail on selection. Returns True if anything
    changed.
    """

    from ismp.models import RoleGrant

    if not _roles_asserted(claims):
        return False

    asserted = set(codes_from_claims(claims)) or {DEFAULT_ROLE_CODE}
    user_id = profile.user_id
    now = timezone.now()

    live = list(
        RoleGrant.objects.filter(user_id=user_id, revoked_at__isnull=True)
    )
    live_codes = {grant.role_code for grant in live}
    changed = False

    for code in sorted(asserted - live_codes):
        RoleGrant.objects.create(
            user_id=user_id,
            role_code=code,
            source=RoleGrant.SOURCE_AUTH,
            granted_at=now,
        )
        changed = True

    withdrawn = live_codes - asserted
    if withdrawn:
        RoleGrant.objects.filter(
            user_id=user_id, role_code__in=withdrawn, revoked_at__isnull=True
        ).update(revoked_at=now, revocation_reason="REVOKED_GRANT")
        _withdraw_placements_for_roles(user_id, withdrawn, now)
        changed = True

    return changed


def _withdraw_placements_for_roles(user_id, role_codes, now):
    """Revoke the placements, and any live context, a withdrawn grant left.

    A context naming a revoked placement would keep showing a queue the person
    may no longer see, so it is revoked here as well rather than being allowed
    to fail later on the first request that resolves it.
    """
    from django.contrib.auth import get_user_model

    from ismp.context_service import revoke_for_role
    from ismp.models import RolePlacement

    RolePlacement.objects.filter(
        user_id=user_id,
        role_code__in=role_codes,
        revoked_at__isnull=True,
    ).update(
        revoked_at=now,
        is_active=False,
        revocation_reason="REVOKED_GRANT",
    )

    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None:
        return
    for code in role_codes:
        revoke_for_role(user, code, "REVOKED_GRANT")


def sync_placement(profile, claims):
    """Copy the campus and department Auth sends onto a profile.

    A field is only changed when Auth names exactly one and ISMP has a match,
    so missing or multiple placements leave ISMP's value alone.

    Since authority moved to ``RolePlacement`` this also records the placement
    itself, but only where ISMP can prove it: Auth sends ``campuses`` and
    ``departments`` as two *independent* lists, so a person named against two
    campuses and three departments could be in any of six places. Pairing them
    would be inventing facts. A placement is therefore written only when

    * exactly one campus and exactly one department are named and both resolve,
    * a live :class:`CampusDepartmentOffering` records that the department
      really does run on that campus, and
    * the department is backed by an offering rather than assumed.

    School and organisation placements are never written here: a school is
    reached through an offering an administrator maintains, and organisation
    scope belongs to Administrators only. Everything this function cannot
    prove is left for the administrator, and reported as a placement-less
    account rather than guessed at.
    """
    from ismp.models import Campus, Department

    claims = claims or {}

    campus = _single_match(Campus, _claim_names(claims, "campuses"))
    department = _single_match(
        Department, _claim_names(claims, "departments")
    )

    # The legacy mirror the profile has always kept. Unchanged behaviour: a
    # field moves only when Auth is unambiguous and ISMP has the match.
    changed = []
    for value, field in ((campus, "campus"), (department, "department")):
        if value is not None and getattr(profile, f"{field}_id") != value.pk:
            setattr(profile, field, value)
            changed.append(field)
    if changed:
        profile.save(update_fields=changed)

    if _sync_role_placements(profile, claims, campus, department):
        changed.append("role_placement")
    return bool(changed)


def _claim_names(claims, key):
    """The non-empty strings a claim list carries, in order."""
    raw = (claims or {}).get(key)
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    names = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            names.append(item.strip())
    return names


def _single_match(model, names):
    """The one record ``names`` identifies, or ``None`` when it names none.

    Deliberately returns ``None`` for more than one name: two campuses is not
    a placement, it is a question.
    """
    if len(names) != 1:
        return None
    return model.objects.filter(name__iexact=names[0]).first()


def _sync_role_placements(profile, claims, campus, department):
    """Write the placements the claims actually prove. Returns True if any."""
    from ismp.models import (
        ADMINISTRATOR_ROLE_CODE,
        SCOPE_CAMPUS,
        SCOPE_ORGANISATION,
        CampusDepartmentOffering,
        RoleGrant,
        RolePlacement,
    )

    codes = codes_from_claims(claims)
    if not codes:
        return False

    user_id = profile.user_id
    written = False

    # An Administrator's placement is the organisation itself; there is no
    # campus or department to name, and ``placement_organisation_is_admin_only``
    # makes that the only shape the database will accept.
    if ADMINISTRATOR_ROLE_CODE in codes:
        _, created = RolePlacement.objects.get_or_create(
            user_id=user_id,
            role_code=ADMINISTRATOR_ROLE_CODE,
            scope_kind=SCOPE_ORGANISATION,
            revoked_at__isnull=True,
            defaults={"source": RoleGrant.SOURCE_AUTH},
        )
        written = written or created

    if campus is None or department is None:
        return written

    offering = CampusDepartmentOffering.objects.filter(
        campus=campus, department=department, is_active=True
    ).first()
    if offering is None:
        # No record that this department runs on this campus. Creating the
        # placement anyway would grant authority over a pairing nobody
        # confirmed, so it is left for the administrator to record.
        logger.warning(
            "Auth names department %s at campus %s for user %s but no active "
            "offering exists; no placement written.",
            department.pk,
            campus.pk,
            user_id,
        )
        return written

    for code in codes:
        if code == ADMINISTRATOR_ROLE_CODE:
            continue
        _, created = RolePlacement.objects.get_or_create(
            user_id=user_id,
            role_code=code,
            scope_kind=SCOPE_CAMPUS,
            campus_offering=offering,
            revoked_at__isnull=True,
            defaults={"source": RoleGrant.SOURCE_AUTH},
        )
        written = written or created

    return written
