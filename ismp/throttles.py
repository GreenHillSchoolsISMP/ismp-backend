from rest_framework.throttling import AnonRateThrottle


class PublicIncidentThrottle(AnonRateThrottle):
    """Limit how many incident reports one IP address can send per hour.

    AnonRateThrottle only counts callers who are not logged in, so staff and
    signed-in reporters are never limited.
    """

    scope = "public_incident"