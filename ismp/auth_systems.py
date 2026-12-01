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
