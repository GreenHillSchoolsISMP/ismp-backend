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
* **The least privileged code wins.** If somebody somehow holds two codes at
  once, the first match in :data:`ROLE_ORDER` decides, and that order runs
  from Staff upwards.

The labels on the right must match ``UserProfile.ROLE_CHOICES`` exactly;
``test_auth_roles.py`` asserts that, because a mismatch would be stored happily by
the CharField and then show up as an unknown role in the interface.

A claim may name a role three ways, all compared case-insensitively:

* a code with the ISMP prefix -- ``ismp.administrator``;
* a code prefixed with an older system name -- the system was once called
  "Incident Service Management", so ``incident_service_management.administrator``
  has to keep working (see :func:`ismp.auth_systems.ismp_system_names`);
* the bare role name Auth shows -- ``Administrator``, ``Campus Action Officer``.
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
    "ismp.student": "Student",
    "ismp.parent": "Parent",
    "ismp.campus_action_officer": "Campus Action Officer",
    "ismp.department_supervisor": "Department Supervisor",
    "ismp.department_head": "Department Head",
    "ismp.administrator": "Administrator",
}

# Least privileged first: this is the tie-break when more than one code is
# present, so an extra grant can never escalate anybody.
ROLE_ORDER = (
    "ismp.staff",
    "ismp.teacher",
    "ismp.student",
    "ismp.parent",
    "ismp.campus_action_officer",
    "ismp.department_supervisor",
    "ismp.department_head",
    "ismp.administrator",
)


def _name_key(text):
    """The key a role name and a code suffix share: "Campus Action Officer"."""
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


def _code(value):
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
    """The ``UserProfile.role`` label these claims describe."""
    granted = set(codes_from_claims(claims))
    for code in ROLE_ORDER:
        if code in granted:
            return ROLE_BY_CODE[code]
    return DEFAULT_ROLE
