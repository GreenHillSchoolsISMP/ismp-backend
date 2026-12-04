"""The names GreenHill Auth uses for ISMP in the claims it sends.

Auth puts a system's *name* in ``authorized_systems``, and builds a role code
from that name slugged: a system called "ISMP" sends ``ismp.administrator``,
and one called "Incident Service Management" sends
``incident_service_management.administrator``. ISMP was renamed, so both names
have to be understood until every account has moved across.
"""

from django.conf import settings

DEFAULT_ISMP_SYSTEM_NAMES = ("ISMP", "Incident Service Management")


def ismp_system_names():
    """Every name Auth may use for ISMP, trimmed; the defaults when unset."""
    configured = getattr(settings, "ISMP_AUTH_SYSTEM_NAMES", None)
    if isinstance(configured, str):
        configured = configured.split(",")
    names = [
        name.strip()
        for name in (configured or ())
        if isinstance(name, str) and name.strip()
    ]
    return names or list(DEFAULT_ISMP_SYSTEM_NAMES)


def clean_system_names(names):
    """The system names in ``names`` that may be passed on, in order.

    Anything that is not a non-blank string is dropped and each name is
    trimmed, so a malformed claim cannot reach the switcher and the same name
    with different padding compares equal.
    """

    if not isinstance(names, (list, tuple)):
        return []
    return [
        name.strip()
        for name in names
        if isinstance(name, str) and name.strip()
    ]


def authorized_systems_from_claims(claims):
    """The clean ``authorized_systems`` list in Auth's claims, or ``[]``.

    This is the one list Auth sends in the ID token and ``/o/userinfo/``
    answer; the same names decide whether ISMP may be opened.
    """

    if not isinstance(claims, dict):
        return []
    return clean_system_names(claims.get("authorized_systems"))
