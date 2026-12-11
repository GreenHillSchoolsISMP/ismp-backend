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

from django.utils.text import slugify

from ismp.auth_systems import ismp_system_names

ISMP_ROLE_PREFIX = "ismp."

# The label used whenever the claims do not carry a code we understand.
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


def sync_placement(profile, claims):
    """Copy the campus and department Auth sends onto a profile.

    A field is only changed when Auth names exactly one and ISMP has a match,
    so missing or multiple placements leave ISMP's value alone.
    """
    from ismp.models import Campus, Department

    changed = []
    for claim, field, model in (
        ("campuses", "campus", Campus),
        ("departments", "department", Department),
    ):
        names = claims.get(claim)
        if not isinstance(names, list) or len(names) != 1:
            continue
        match = model.objects.filter(name__iexact=str(names[0]).strip()).first()
        if match and getattr(profile, f"{field}_id") != match.pk:
            setattr(profile, field, match)
            changed.append(field)

    if changed:
        profile.save(update_fields=changed)
    return bool(changed)
